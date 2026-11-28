/**
 * API client to communicate with the FastAPI backend and routing services.
 */

// Backend URL is set via VITE_API_BASE_URL environment variable.
// In production (Vercel), set VITE_API_BASE_URL=https://your-app.onrender.com in the Vercel dashboard.
// Fallback to localhost for local development.
export const BACKEND_URL = (
  (typeof import.meta !== 'undefined' && import.meta.env && import.meta.env.VITE_API_BASE_URL) ||
  'http://localhost:8000'
).replace(/\/+$/, '');

// Cache for road routing to prevent unnecessary API traffic and provide instant updates
const roadRouteCache = new Map();
const CACHE_TTL_MS = 3000; // 3 seconds: allows fresh calculation on each 5-second GPS update while preventing flood

// Storage key for the active trip's cached highway route
export const ACTIVE_ROUTE_CACHE_KEY = 'arraivo_active_trip_route_cache_v1';

/**
 * Precomputes cumulative remaining distance (in kilometers) from each vertex
 * along the route to the final destination.
 *
 * @param {Array<[number, number]>} coords [[lon, lat], ...]
 * @returns {Array<number>}
 */
export function computeCumulativeRemaining(coords) {
  if (!coords || coords.length < 2) return [0.0];
  const n = coords.length;
  const cum = new Array(n).fill(0.0);
  let total = 0.0;
  for (let i = n - 2; i >= 0; i--) {
    const p1 = coords[i];
    const p2 = coords[i + 1];
    const segDist = haversineDistanceKm(p1[1], p1[0], p2[1], p2[0]);
    total += segDist;
    cum[i] = Number(total.toFixed(3));
  }
  cum[n - 1] = 0.0;
  return cum;
}

/**
 * Persists full driving route geometry and cumulative remaining distances
 * to localStorage for offline navigation and alarm threshold detection.
 */
export function saveTripRouteToCache(destLat, destLng, routeData) {
  try {
    if (!destLat || !destLng || !routeData) return null;
    const payload = {
      dest_lat: Number(destLat),
      dest_lng: Number(destLng),
      dest_name: routeData.dest_name || routeData.destination_name || 'Destination',
      alert_distance_km: Number(routeData.alert_distance_km || routeData.alert_distance || 2.5),
      total_distance_km: Number(routeData.total_distance_km || routeData.distance_km || 0.0),
      total_duration_min: Number(routeData.total_duration_min || routeData.duration_min || 0.0),
      total_duration_text: routeData.total_duration_text || routeData.duration_text || '',
      coordinates: routeData.coordinates || routeData.route_geometry || [],
      cumulative_remaining_km:
        routeData.cumulative_remaining_km ||
        computeCumulativeRemaining(routeData.coordinates || routeData.route_geometry || []),
      cached_timestamp: Date.now(),
    };
    localStorage.setItem(ACTIVE_ROUTE_CACHE_KEY, JSON.stringify(payload));
    return payload;
  } catch (err) {
    console.warn('[saveTripRouteToCache] Local storage warning:', err);
    return null;
  }
}

/**
 * Retrieves the cached driving route from localStorage if it matches the target destination.
 */
export function getCachedTripRoute(destLat, destLng) {
  try {
    const raw = localStorage.getItem(ACTIVE_ROUTE_CACHE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (!parsed || !parsed.coordinates || parsed.coordinates.length < 2) return null;
    if (destLat != null && destLng != null) {
      const dLatDiff = Math.abs(Number(parsed.dest_lat) - Number(destLat));
      const dLngDiff = Math.abs(Number(parsed.dest_lng) - Number(destLng));
      if (dLatDiff > 0.015 || dLngDiff > 0.015) {
        return null;
      }
    }
    return parsed;
  } catch (err) {
    console.warn('[getCachedTripRoute] Retrieval error:', err);
    return null;
  }
}

/**
 * Performs orthogonal map-matching of current GPS fix onto the cached highway route polyline.
 * Computes remaining road driving distance along the highway path.
 * Detects off-route deviations (> 1.5 km).
 *
 * @param {number} curLat
 * @param {number} curLng
 * @param {Object} cachedRoute
 * @returns {{
 *   remainingRoadKm: number,
 *   crossTrackKm: number,
 *   isOffRoute: boolean,
 *   segmentIndex: number,
 *   progressFraction: number
 * }}
 */
export function matchOfflineRoute(curLat, curLng, cachedRoute) {
  if (!cachedRoute || !cachedRoute.coordinates || cachedRoute.coordinates.length < 2) {
    return null;
  }

  const coords = cachedRoute.coordinates;
  const cum = cachedRoute.cumulative_remaining_km || computeCumulativeRemaining(coords);
  const n = coords.length;

  let minCrossTrackKm = Infinity;
  let bestSegIndex = 0;
  let bestU = 0.0;
  let bestRemainingKm = cum[0];

  const straightToDest = haversineDistanceKm(curLat, curLng, cachedRoute.dest_lat, cachedRoute.dest_lng);

  for (let i = 0; i < n - 1; i++) {
    const p1 = coords[i];     // [lon, lat]
    const p2 = coords[i + 1]; // [lon, lat]

    const lat1 = p1[1];
    const lon1 = p1[0];
    const lat2 = p2[1];
    const lon2 = p2[0];

    // Orthogonal projection on localized Cartesian plane
    const midLatRad = ((lat1 + lat2) / 2.0) * (Math.PI / 180.0);
    const cosLat = Math.cos(midLatRad);

    const dx = (lon2 - lon1) * cosLat;
    const dy = lat2 - lat1;
    const px = (curLng - lon1) * cosLat;
    const py = curLat - lat1;

    const segLenSq = dx * dx + dy * dy;
    let u = 0.0;
    if (segLenSq > 1e-12) {
      u = (px * dx + py * dy) / segLenSq;
      if (u < 0.0) u = 0.0;
      else if (u > 1.0) u = 1.0;
    }

    const projLat = lat1 + u * (lat2 - lat1);
    const projLon = lon1 + u * (lon2 - lon1);

    const crossDist = haversineDistanceKm(curLat, curLng, projLat, projLon);
    if (crossDist < minCrossTrackKm) {
      minCrossTrackKm = crossDist;
      bestSegIndex = i;
      bestU = u;

      const segDistance = haversineDistanceKm(lat1, lon1, lat2, lon2);
      const remainingFromSeg = (1.0 - u) * segDistance + cum[i + 1];
      bestRemainingKm = Number(remainingFromSeg.toFixed(2));
    }
  }

  // If user is within 300m of destination point, snap to minimal distance
  if (straightToDest <= 0.3) {
    bestRemainingKm = Math.min(bestRemainingKm, straightToDest);
  }

  const isOffRoute = minCrossTrackKm > 1.5;

  return {
    remainingRoadKm: Math.max(0.0, bestRemainingKm),
    crossTrackKm: Number(minCrossTrackKm.toFixed(3)),
    isOffRoute,
    segmentIndex: bestSegIndex,
    progressFraction: bestU,
  };
}

/**
 * Pre-caches driving road route geometry before travelling or when trip starts.
 * Queries backend /api/trip/cache-route or falls back to direct OSRM.
 */
export async function cacheRouteBeforeTravel({
  startLat,
  startLng,
  destLat,
  destLng,
  destName,
  alertDistance,
}) {
  if (startLat == null || startLng == null || destLat == null || destLng == null) {
    return null;
  }

  // 1. Try Backend cache route endpoint first
  try {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 3500);
    const resp = await fetch(`${BACKEND_URL}/api/trip/cache-route`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        start_latitude: Number(startLat),
        start_longitude: Number(startLng),
        destination_latitude: Number(destLat),
        destination_longitude: Number(destLng),
        destination_name: destName || 'Destination',
        alert_distance: Number(alertDistance) || 2.5,
      }),
      signal: controller.signal,
    });
    clearTimeout(timeoutId);

    if (resp.ok) {
      const data = await resp.json();
      if (data && data.success && data.coordinates && data.coordinates.length > 0) {
        saveTripRouteToCache(destLat, destLng, data);
        return data;
      }
    }
  } catch (err) {
    console.warn('[cacheRouteBeforeTravel] Backend route caching attempt notice:', err?.message || err);
  }

  // 2. Native Offline A* Full Route Geometry
  const isNative = typeof window !== 'undefined' && window.Capacitor && typeof window.Capacitor.isNativePlatform === 'function' && window.Capacitor.isNativePlatform();
  if (isNative && window.Capacitor.Plugins && window.Capacitor.Plugins.LocationEnabler && typeof window.Capacitor.Plugins.LocationEnabler.calculateRouteOffline === 'function') {
    try {
      const res = await window.Capacitor.Plugins.LocationEnabler.calculateRouteOffline({
        startLat: Number(startLat),
        startLng: Number(startLng),
        destLat: Number(destLat),
        destLng: Number(destLng),
      });
      if (res && res.success && res.coordinates && res.coordinates.length > 0) {
        const routeData = {
          success: true,
          destination_name: destName || 'Destination',
          destination_latitude: Number(destLat),
          destination_longitude: Number(destLng),
          start_latitude: Number(startLat),
          start_longitude: Number(startLng),
          alert_distance_km: Number(alertDistance) || 2.5,
          total_distance_km: res.distance_km,
          total_duration_min: res.duration_min,
          total_duration_text: res.duration_text,
          route_type: res.route_type || 'road',
          coordinates: res.coordinates,
          cumulative_remaining_km: res.cumulative_remaining_km || computeCumulativeRemaining(res.coordinates),
          cached_at: Date.now(),
        };
        saveTripRouteToCache(destLat, destLng, routeData);
        return routeData;
      }
    } catch (err) {
      console.warn('[cacheRouteBeforeTravel] Native A* offline route caching notice:', err?.message || err);
    }
  }

  return null;
}

/**
 * Format duration minutes into human-readable string (e.g. '5 hr 1 min' or '45 min').
 */
export function formatDuration(durationMinutes) {
  if (!durationMinutes || durationMinutes <= 0) return '';
  const totalMins = Math.round(durationMinutes);
  if (totalMins < 60) return `${totalMins} min`;
  const hours = Math.floor(totalMins / 60);
  const mins = totalMins % 60;
  return mins === 0 ? `${hours} hr` : `${hours} hr ${mins} min`;
}

/**
 * Calculate straight-line spherical distance via Haversine formula (fallback).
 * Strictly guards against invalid, negative, NaN, or non-finite coordinate values.
 */
export function haversineDistanceKm(lat1, lon1, lat2, lon2) {
  if (lat1 == null || lon1 == null || lat2 == null || lon2 == null) {
    return 0.0;
  }

  const nLat1 = Number(lat1);
  const nLon1 = Number(lon1);
  const nLat2 = Number(lat2);
  const nLon2 = Number(lon2);

  if (
    !Number.isFinite(nLat1) ||
    !Number.isFinite(nLon1) ||
    !Number.isFinite(nLat2) ||
    !Number.isFinite(nLon2)
  ) {
    return 0.0;
  }

  // Same coordinates or negligible distance (< 5 meters)
  if (Math.abs(nLat1 - nLat2) < 0.00005 && Math.abs(nLon1 - nLon2) < 0.00005) {
    return 0.0;
  }

  const R = 6371.0;
  const toRad = (deg) => (deg * Math.PI) / 180;
  const dLat = toRad(nLat2 - nLat1);
  const dLon = toRad(nLon2 - nLon1);
  const a =
    Math.sin(dLat / 2) * Math.sin(dLat / 2) +
    Math.cos(toRad(nLat1)) * Math.cos(toRad(nLat2)) * Math.sin(dLon / 2) * Math.sin(dLon / 2);
  const safeA = Math.min(1.0, Math.max(0.0, a));
  const c = 2 * Math.atan2(Math.sqrt(safeA), Math.sqrt(Math.max(0.0, 1.0 - safeA)));
  const dist = Number((R * c).toFixed(2));
  return Number.isFinite(dist) && !Number.isNaN(dist) ? Math.max(0, dist) : 0.0;
}

async function tryNativeOfflineAStar(nLat1, nLon1, nLat2, nLon2) {
  const isNative =
    typeof window !== 'undefined' &&
    window.Capacitor &&
    typeof window.Capacitor.isNativePlatform === 'function' &&
    window.Capacitor.isNativePlatform();
  if (
    !isNative ||
    !window.Capacitor.Plugins ||
    !window.Capacitor.Plugins.LocationEnabler ||
    typeof window.Capacitor.Plugins.LocationEnabler.calculateRouteOffline !== 'function'
  ) {
    return null;
  }
  try {
    const res = await window.Capacitor.Plugins.LocationEnabler.calculateRouteOffline({
      startLat: nLat1,
      startLng: nLon1,
      destLat: nLat2,
      destLng: nLon2,
    });
    if (
      res &&
      res.success &&
      res.distance_km != null &&
      Number.isFinite(Number(res.distance_km)) &&
      res.route_type !== 'unavailable'
    ) {
      const distKm = Math.max(0, Number(res.distance_km));
      const coords = Array.isArray(res.coordinates) ? res.coordinates : [];
      if (coords.length > 1) {
        saveTripRouteToCache(nLat2, nLon2, {
          destination_latitude: nLat2,
          destination_longitude: nLon2,
          total_distance_km: distKm,
          total_duration_min: res.duration_min || 0,
          total_duration_text: res.duration_text || '',
          coordinates: coords,
          cumulative_remaining_km: res.cumulative_remaining_km || computeCumulativeRemaining(coords),
        });
      }
      return {
        distanceKm: distKm,
        durationMin: res.duration_min != null ? Number(res.duration_min) : 0,
        durationText: res.duration_text || '',
        routeType: 'road',
        routeSource: res.route_source || 'offline_astar',
        coordinates: coords,
      };
    }
  } catch (pluginErr) {
    console.warn('[Routing] Native offline A* notice:', pluginErr?.message || pluginErr);
  }
  return null;
}

async function tryLiveOsrmDirect(nLat1, nLon1, nLat2, nLon2) {
  const urls = [
    `https://router.project-osrm.org/route/v1/driving/${nLon1.toFixed(6)},${nLat1.toFixed(6)};${nLon2.toFixed(6)},${nLat2.toFixed(6)}?overview=full&geometries=geojson`,
    `https://routing.openstreetmap.de/routed-car/route/v1/driving/${nLon1.toFixed(6)},${nLat1.toFixed(6)};${nLon2.toFixed(6)},${nLat2.toFixed(6)}?overview=full&geometries=geojson`,
  ];
  for (const url of urls) {
    try {
      const controller = new AbortController();
      const timeoutId = setTimeout(() => controller.abort(), 3500);
      const resp = await fetch(url, { signal: controller.signal });
      clearTimeout(timeoutId);
      if (!resp.ok) continue;
      const data = await resp.json();
      const primary = data && data.code === 'Ok' && Array.isArray(data.routes) && data.routes[0];
      if (!primary || !Number.isFinite(Number(primary.distance))) continue;
      const distKm = Math.max(0, Math.round((Number(primary.distance) / 1000.0) * 100) / 100);
      const durMin = Math.round(Math.max(0, Number(primary.duration || 0) / 60.0) * 10) / 10;
      const durText = formatDuration(durMin);
      const coords = Array.isArray(primary.geometry?.coordinates) ? primary.geometry.coordinates : [];
      if (coords.length > 1) {
        saveTripRouteToCache(nLat2, nLon2, {
          destination_latitude: nLat2,
          destination_longitude: nLon2,
          total_distance_km: distKm,
          total_duration_min: durMin,
          total_duration_text: durText,
          coordinates: coords,
          cumulative_remaining_km: computeCumulativeRemaining(coords),
        });
      }
      return {
        distanceKm: distKm,
        durationMin: durMin,
        durationText: durText,
        routeType: 'road',
        routeSource: 'online_osrm',
        coordinates: coords,
      };
    } catch (_) {
      // Offline or blocked mirror; try next
    }
  }
  return null;
}

/**
 * Fetch actual driving/road distance enforcing strict priority:
 * 1. offline_astar (native OSM graph)
 * 2. online_osrm (backend or direct OSRM)
 * 3. cached_road
 */
export async function fetchOsrmRoadDistance(lat1, lon1, lat2, lon2) {
  if (
    lat1 == null || lon1 == null || lat2 == null || lon2 == null ||
    !Number.isFinite(Number(lat1)) || !Number.isFinite(Number(lon1)) ||
    !Number.isFinite(Number(lat2)) || !Number.isFinite(Number(lon2))
  ) {
    return null;
  }

  const nLat1 = Number(lat1);
  const nLon1 = Number(lon1);
  const nLat2 = Number(lat2);
  const nLon2 = Number(lon2);

  if (Math.abs(nLat1 - nLat2) < 0.00015 && Math.abs(nLon1 - nLon2) < 0.00015) {
    return {
      distanceKm: 0.0,
      durationMin: 0.0,
      durationText: '0 min',
      routeType: 'road',
      routeSource: 'offline_astar',
    };
  }

  const cacheKey = `${nLat1.toFixed(5)},${nLon1.toFixed(5)}-${nLat2.toFixed(5)},${nLon2.toFixed(5)}`;
  const cached = roadRouteCache.get(cacheKey);
  if (cached && Date.now() - cached.timestamp < CACHE_TTL_MS) {
    return cached.data;
  }

  // 1. Native Offline A* Engine via LocationEnabler plugin
  const nativeRes = await tryNativeOfflineAStar(nLat1, nLon1, nLat2, nLon2);
  if (nativeRes) {
    roadRouteCache.set(cacheKey, { timestamp: Date.now(), data: nativeRes });
    return nativeRes;
  }

  // 2a. Local Backend /calculate-distance
  try {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 2500);
    const resp = await fetch(`${BACKEND_URL}/calculate-distance`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        current_latitude: nLat1,
        current_longitude: nLon1,
        destination_latitude: nLat2,
        destination_longitude: nLon2,
        alert_distance: 2.5,
      }),
      signal: controller.signal,
    });
    clearTimeout(timeoutId);

    if (resp.ok) {
      const data = await resp.json();
      if (
        data &&
        data.distance_km != null &&
        Number.isFinite(Number(data.distance_km)) &&
        data.route_type !== 'unavailable' &&
        data.is_valid !== false
      ) {
        const coords = data.route_geometry || [];
        if (coords.length > 1) {
          saveTripRouteToCache(nLat2, nLon2, {
            destination_latitude: nLat2,
            destination_longitude: nLon2,
            total_distance_km: Number(data.distance_km),
            total_duration_min: data.duration_min || 0,
            total_duration_text: data.duration_text || '',
            coordinates: coords,
            cumulative_remaining_km: computeCumulativeRemaining(coords),
          });
        }
        const result = {
          distanceKm: Number(data.distance_km),
          durationMin: data.duration_min || 0,
          durationText: data.duration_text || '',
          routeType: data.route_type || 'road',
          routeSource: data.calculation_source || 'offline_astar',
          coordinates: coords,
        };
        roadRouteCache.set(cacheKey, { timestamp: Date.now(), data: result });
        return result;
      }
    }
  } catch (backendErr) {
    console.warn('[fetchRoadDistance] Backend routing notice:', backendErr?.message || backendErr);
  }

  // 2b. Live OSRM direct routing fallback
  const osrmRes = await tryLiveOsrmDirect(nLat1, nLon1, nLat2, nLon2);
  if (osrmRes) {
    roadRouteCache.set(cacheKey, { timestamp: Date.now(), data: osrmRes });
    return osrmRes;
  }

  // 3. Fallback: match against cached trip route if already present
  const cachedRoute = getCachedTripRoute(nLat2, nLon2);
  if (cachedRoute && cachedRoute.coordinates && cachedRoute.coordinates.length >= 2) {
    const match = matchOfflineRoute(nLat1, nLon1, cachedRoute);
    if (match && !match.isOffRoute) {
      const distKm = Math.max(0.0, match.remainingRoadKm);
      const durMin = Math.round(Math.max(1.0, (distKm / 45.0) * 60.0) * 10.0) / 10.0;
      const result = {
        distanceKm: distKm,
        durationMin: durMin,
        durationText: formatDuration(durMin),
        routeType: 'cached_road',
        routeSource: 'cached_road',
        coordinates: cachedRoute.coordinates,
      };
      return result;
    }
  }

  return null;
}

/**
 * Calculates real driving/road distance between current location and destination.
 * Checks alert distance threshold, computes travelled distance from start,
 * synchronizes with FastAPI backend when reachable, and falls back seamlessly.
 *
 * @param {Object} params
 * @param {number} params.currentLat
 * @param {number} params.currentLng
 * @param {number} params.destLat
 * @param {number} params.destLng
 * @param {number} params.alertDistance
 * @param {number} [params.startLat]
 * @param {number} [params.startLng]
 * @returns {Promise<{
 *   distance_km: number,
 *   alert: boolean,
 *   message: string,
 *   route_type: string,
 *   duration_min: number|null,
 *   duration_text: string|null,
 *   straight_line_km: number,
 *   travelled_distance_km: number,
 *   initial_distance_km: number
 * }>}
 */
export async function calculateDistance({
  currentLat,
  currentLng,
  destLat,
  destLng,
  alertDistance,
  startLat,
  startLng,
  previousLat,
  previousLng,
  accumulatedTravelledKm,
  accuracy,
  timestamp,
  tripId = 'active-trip',
}) {
  const currentLatitude = Number(currentLat);
  const currentLongitude = Number(currentLng);
  const destinationLatitude = Number(destLat);
  const destinationLongitude = Number(destLng);
  const alertDistKm = Math.max(0.1, Number(alertDistance) || 3.0);

  // 1. Instant baseline straight-line distance (0ms, 100% reliable)
  const straightKm = haversineDistanceKm(
    currentLatitude,
    currentLongitude,
    destinationLatitude,
    destinationLongitude
  );

  // Calculate local travelled distance fallback
  let localTravelledKm = accumulatedTravelledKm != null ? Number(accumulatedTravelledKm) : 0.0;
  if (previousLat != null && previousLng != null) {
    const stepDelta = haversineDistanceKm(
      Number(previousLat),
      Number(previousLng),
      currentLatitude,
      currentLongitude
    );
    if (stepDelta >= 0.008 && stepDelta <= 0.35) {
      localTravelledKm = Number((localTravelledKm + stepDelta).toFixed(2));
    }
  } else if (localTravelledKm === 0.0 && startLat != null && startLng != null) {
    localTravelledKm = haversineDistanceKm(
      Number(startLat),
      Number(startLng),
      currentLatitude,
      currentLongitude
    );
  }

  // 1. Priority 1: Native Offline A* Engine over local India OSM road graph packs
  const offlineRes = await tryNativeOfflineAStar(
    currentLatitude,
    currentLongitude,
    destinationLatitude,
    destinationLongitude
  );
  if (offlineRes && Number.isFinite(offlineRes.distanceKm)) {
    const distKm = Math.max(0, offlineRes.distanceKm);
    const isAlert = distKm <= alertDistKm;
    const durText = offlineRes.durationText ? ` (~${offlineRes.durationText})` : '';
    const message = isAlert
      ? `WAKE UP! Your destination is approximately ${distKm} km away${durText} (alert threshold: ${alertDistKm} km). Get ready to get down!`
      : `On the way. You are ${distKm} km (road driving distance)${durText} from destination. Alarm will trigger at ${alertDistKm} km.`;

    return {
      distance_km: distKm,
      road_distance_km: distKm,
      alert: isAlert,
      message,
      route_type: 'road',
      route_source: 'offline_astar',
      duration_min: offlineRes.durationMin,
      duration_text: offlineRes.durationText,
      straight_line_km: straightKm,
      travelled_distance_km: Math.max(0, localTravelledKm),
      initial_distance_km: distKm,
      is_valid: true,
      calculation_source: 'offline_astar',
    };
  }

  // 2a. Priority 2: Backend API (server offline A* + live OSRM fallback + enriched travelled metrics)
  try {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 2800);

    const payload = {
      current_latitude: currentLatitude,
      current_longitude: currentLongitude,
      destination_latitude: destinationLatitude,
      destination_longitude: destinationLongitude,
      alert_distance: alertDistKm,
      start_latitude: startLat != null ? Number(startLat) : undefined,
      start_longitude: startLng != null ? Number(startLng) : undefined,
      previous_latitude: previousLat != null ? Number(previousLat) : undefined,
      previous_longitude: previousLng != null ? Number(previousLng) : undefined,
      accumulated_travelled_km: localTravelledKm,
      accuracy: accuracy != null ? Number(accuracy) : undefined,
      timestamp: timestamp || undefined,
      trip_id: tripId || undefined,
    };

    const response = await fetch(`${BACKEND_URL}/calculate-distance`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      signal: controller.signal,
    });
    clearTimeout(timeoutId);

    if (response.ok) {
      const backendResult = await response.json();
      const isVerified =
        backendResult &&
        backendResult.distance_km != null &&
        Number.isFinite(Number(backendResult.distance_km)) &&
        backendResult.route_type !== 'unavailable' &&
        backendResult.is_valid !== false;
      if (isVerified) {
        const isRoad = ['road', 'cached_road', 'offline_astar'].includes(backendResult.route_type || 'road');
        if (backendResult.route_geometry && backendResult.route_geometry.length > 1) {
          saveTripRouteToCache(destinationLatitude, destinationLongitude, {
            ...backendResult,
            coordinates: backendResult.route_geometry,
            dest_lat: destinationLatitude,
            dest_lng: destinationLongitude,
            alert_distance_km: alertDistKm,
          });
        }
        return {
          distance_km: Math.max(0, Number(backendResult.distance_km)),
          road_distance_km:
            backendResult.road_distance_km != null
              ? Number(backendResult.road_distance_km)
              : (isRoad ? Number(backendResult.distance_km) : null),
          alert: Boolean(backendResult.alert),
          message: backendResult.message || '',
          route_type: backendResult.route_type || 'road',
          route_source: backendResult.calculation_source || (isRoad ? 'offline_astar' : 'unavailable'),
          duration_min: backendResult.duration_min != null ? Math.max(0, Number(backendResult.duration_min)) : null,
          duration_text: backendResult.duration_text || '',
          straight_line_km: Math.max(0, Number(backendResult.straight_line_km ?? straightKm)),
          travelled_distance_km: Math.max(0, Number(backendResult.travelled_distance_km ?? localTravelledKm)),
          initial_distance_km:
            backendResult.initial_distance_km != null
              ? Math.max(0, Number(backendResult.initial_distance_km))
              : Number(backendResult.distance_km),
          is_valid: Boolean(backendResult.is_valid ?? isRoad),
          calculation_source: backendResult.calculation_source || (isRoad ? 'offline_astar' : 'unavailable'),
        };
      }
    }
  } catch (err) {
    // Backend offline or slow network: continue to direct live OSRM fallback
  }

  // 2b. Live OSRM routing fallback when offline graph cannot route & internet is available
  const osrmRes = await tryLiveOsrmDirect(
    currentLatitude,
    currentLongitude,
    destinationLatitude,
    destinationLongitude
  );
  if (osrmRes && Number.isFinite(osrmRes.distanceKm)) {
    const distKm = Math.max(0, osrmRes.distanceKm);
    const isAlert = distKm <= alertDistKm;
    const durText = osrmRes.durationText ? ` (~${osrmRes.durationText})` : '';
    const message = isAlert
      ? `WAKE UP! Your destination is approximately ${distKm} km away${durText} (alert threshold: ${alertDistKm} km). Get ready to get down!`
      : `On the way. You are ${distKm} km (road driving distance)${durText} from destination. Alarm will trigger at ${alertDistKm} km.`;

    return {
      distance_km: distKm,
      road_distance_km: distKm,
      alert: isAlert,
      message,
      route_type: 'road',
      route_source: 'online_osrm',
      duration_min: osrmRes.durationMin,
      duration_text: osrmRes.durationText,
      straight_line_km: straightKm,
      travelled_distance_km: Math.max(0, localTravelledKm),
      initial_distance_km: distKm,
      is_valid: true,
      calculation_source: 'online_osrm',
    };
  }

  // 4. Reliable Offline Cached Highway Route Matching
  // When internet connectivity is unavailable, match GPS coordinates to the pre-cached route geometry.
  const cachedRoute = getCachedTripRoute(destinationLatitude, destinationLongitude);
  if (cachedRoute && cachedRoute.coordinates && cachedRoute.coordinates.length >= 2) {
    const match = matchOfflineRoute(currentLatitude, currentLongitude, cachedRoute);
    if (match && !match.isOffRoute) {
      const distKm = Math.max(0.0, match.remainingRoadKm);
      const isAlert = distKm <= alertDistKm;
      const durMin = Math.round(Math.max(1.0, (distKm / 45.0) * 60.0));
      const durText = durMin < 60 ? `${durMin} min` : `${Math.floor(durMin / 60)} hr ${durMin % 60} min`;
      const timePart = ` (~${durText})`;
      const message = isAlert
        ? `WAKE UP! Your destination is approximately ${distKm} km away${timePart} (alert threshold: ${alertDistKm} km, offline route verified). Get ready to get down!`
        : `On the way (Offline). You are ${distKm} km (cached highway road distance)${timePart} from destination. Alarm will trigger at ${alertDistKm} km.`;

      return {
        distance_km: distKm,
        road_distance_km: distKm,
        alert: isAlert,
        message,
        route_type: 'cached_road',
        duration_min: durMin,
        duration_text: durText,
        straight_line_km: straightKm,
        travelled_distance_km: Math.max(0, localTravelledKm),
        initial_distance_km: cachedRoute.total_distance_km || distKm,
        is_valid: true,
        calculation_source: 'offline_cached_route',
      };
    } else if (match && match.isOffRoute) {
      console.warn(`[calculateDistance] Off-route detected: cross-track error ${match.crossTrackKm} km > 1.5 km`);
    }
  }

  // 5. Unavailable — road distance strictly cannot be determined without a verified route.
  // STRICT RULE: NEVER misreport straight-line Haversine distance as road distance.
  //              NEVER trigger an alarm when distance is unavailable.
  //              Straight-line is preserved in straight_line_km for reference only.
  return {
    distance_km: null,
    road_distance_km: null,
    alert: false,
    message: `Road distance unavailable. Routing services unreachable and no cached route exists. Straight-line reference: ${straightKm} km.`,
    route_type: 'unavailable',
    duration_min: null,
    duration_text: null,
    straight_line_km: straightKm,
    travelled_distance_km: Math.max(0, localTravelledKm),
    initial_distance_km: null,
    is_valid: false,
    calculation_source: 'unavailable',
  };
}

/**
 * Health check to verify if the FastAPI server is reachable.
 */
export async function checkBackendHealth() {
  try {
    const res = await fetch(`${BACKEND_URL}/health`, {
      method: 'GET',
      headers: { 'Content-Type': 'application/json' },
    });
    return res.ok;
  } catch {
    return false;
  }
}

// ---------------------------------------------------------------------------
// Trip Persistence & Offline Storage
// ---------------------------------------------------------------------------
const LOCAL_STORAGE_TRIPS_KEY = 'arrivo_saved_trips_v2';

export const SEED_TRIPS = [
  {
    id: 'trip-cbe-1',
    destination_name: 'Coimbatore',
    destination_city: 'Tamil Nadu',
    destination_latitude: 11.0168,
    destination_longitude: 76.9558,
    start_latitude: 11.0503,
    start_longitude: 77.0310,
    alert_distance_km: 3.0,
    distance_at_start_km: 5.0,
    status: 'completed',
    start_time: 'Today, 09:55 AM',
    end_time: 'Today, 10:15 AM',
    duration_text: '~ 20 min',
    alarm_triggered: true,
    created_at: 'Today, 10:15 AM',
  },
  {
    id: 'trip-chn-2',
    destination_name: 'Chennai',
    destination_city: 'Tamil Nadu',
    destination_latitude: 13.0827,
    destination_longitude: 80.2707,
    start_latitude: 13.0067,
    start_longitude: 80.2206,
    alert_distance_km: 2.0,
    distance_at_start_km: 14.5,
    status: 'completed',
    start_time: 'Yesterday, 06:10 PM',
    end_time: 'Yesterday, 06:45 PM',
    duration_text: '~ 35 min',
    alarm_triggered: true,
    created_at: 'Yesterday, 6:45 PM',
  },
  {
    id: 'trip-mdu-3',
    destination_name: 'Madurai',
    destination_city: 'Tamil Nadu',
    destination_latitude: 9.9252,
    destination_longitude: 78.1198,
    start_latitude: 9.9800,
    start_longitude: 78.1500,
    alert_distance_km: 3.0,
    distance_at_start_km: 8.4,
    status: 'completed',
    start_time: '12 Oct 2025, 02:00 PM',
    end_time: '12 Oct 2025, 02:30 PM',
    duration_text: '~ 30 min',
    alarm_triggered: true,
    created_at: '12 Oct 2025, 2:30 PM',
  },
  {
    id: 'trip-try-4',
    destination_name: 'Tiruchirappalli',
    destination_city: 'Tamil Nadu',
    destination_latitude: 10.7905,
    destination_longitude: 78.7047,
    start_latitude: 10.8500,
    start_longitude: 78.7200,
    alert_distance_km: 5.0,
    distance_at_start_km: 12.0,
    status: 'completed',
    start_time: '5 Oct 2025, 10:40 AM',
    end_time: '5 Oct 2025, 11:20 AM',
    duration_text: '~ 40 min',
    alarm_triggered: true,
    created_at: '5 Oct 2025, 11:20 AM',
  },
  {
    id: 'trip-slm-5',
    destination_name: 'Salem',
    destination_city: 'Tamil Nadu',
    destination_latitude: 11.6643,
    destination_longitude: 78.1460,
    start_latitude: 11.7000,
    start_longitude: 78.1800,
    alert_distance_km: 2.0,
    distance_at_start_km: 6.2,
    status: 'completed',
    start_time: '2 Oct 2025, 04:45 PM',
    end_time: '2 Oct 2025, 05:10 PM',
    duration_text: '~ 25 min',
    alarm_triggered: true,
    created_at: '2 Oct 2025, 5:10 PM',
  },
];

export async function fetchTrips() {
  // 1. Try local cache first for instant render
  let localTrips = [];
  try {
    const raw = localStorage.getItem(LOCAL_STORAGE_TRIPS_KEY);
    if (raw) {
      localTrips = JSON.parse(raw);
    }
  } catch (e) {
    console.warn('LocalStorage trips read error:', e);
  }

  // 2. Try fetching from backend
  try {
    const res = await fetch(`${BACKEND_URL}/trips`, { timeout: 3000 });
    if (res.ok) {
      const serverTrips = await res.json();
      if (Array.isArray(serverTrips) && serverTrips.length > 0) {
        localStorage.setItem(LOCAL_STORAGE_TRIPS_KEY, JSON.stringify(serverTrips));
        return serverTrips;
      }
    }
  } catch (err) {
    // Backend unavailable, fallback to local
  }

  if (localTrips && localTrips.length > 0) {
    return localTrips;
  }

  // Fallback to seed trips
  localStorage.setItem(LOCAL_STORAGE_TRIPS_KEY, JSON.stringify(SEED_TRIPS));
  return SEED_TRIPS;
}

export async function saveTrip(tripData) {
  const tripItem = {
    ...tripData,
    id: tripData.id || `trip-${Date.now()}-${Math.random().toString(36).substr(2, 4)}`,
    created_at: tripData.created_at || 'Just now',
  };

  // Update local storage immediately
  try {
    const existing = await fetchTrips();
    const updated = [tripItem, ...existing.filter((t) => t.id !== tripItem.id)];
    localStorage.setItem(LOCAL_STORAGE_TRIPS_KEY, JSON.stringify(updated));
  } catch (e) {}

  // Sync with backend
  try {
    await fetch(`${BACKEND_URL}/trips`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(tripItem),
    });
  } catch (err) {
    console.warn('Backend trip save sync notice:', err.message);
  }

  return tripItem;
}

export async function stopActiveTripBackend(tripId = 'active-trip') {
  try {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 2000);
    await fetch(`${BACKEND_URL}/api/trip/stop`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ trip_id: tripId || 'active-trip' }),
      signal: controller.signal,
    });
    clearTimeout(timeoutId);
    return true;
  } catch (_) {
    return false;
  }
}

export async function deleteTrip(tripId) {
  try {
    const existing = await fetchTrips();
    const filtered = existing.filter((t) => t.id !== tripId);
    localStorage.setItem(LOCAL_STORAGE_TRIPS_KEY, JSON.stringify(filtered));
  } catch (e) {}

  try {
    await fetch(`${BACKEND_URL}/trips/${tripId}`, {
      method: 'DELETE',
    });
  } catch (err) {
    console.warn('Backend trip delete sync notice:', err.message);
  }

  return true;
}

import { searchDestinationsLocally, normalizeQuery } from '../data/destinationsData.js';

/**
 * Searches places, colleges, bus stands, railway stations, and landmarks
 * like Google Maps.
 *
 * Strategy:
 * 1. Checks instant local destinations database with typo tolerance & related places (0ms)
 * 2. Queries FastAPI backend /search-places (fast server-side cache & parallel Nominatim)
 * 3. Fallbacks seamlessly to parallel client-side Nominatim with 2.5s timeout.
 */
export async function searchPlacesOnline(query, userLat = null, userLng = null, signal = null) {
  const trimmed = (query || '').trim();
  if (trimmed.length < 2) return [];

  const biasLat = userLat !== null && !isNaN(userLat) ? Number(userLat) : 11.0168;
  const biasLng = userLng !== null && !isNaN(userLng) ? Number(userLng) : 76.9558;

  const results = [];
  const seenCoords = [];

  function isUnique(lat, lng, name = '') {
    for (const [sLat, sLng, sName] of seenCoords) {
      if (name && sName && name.toLowerCase().trim() === sName.toLowerCase().trim()) {
        return false;
      }
      if (Math.abs(lat - sLat) < 0.0006 && Math.abs(lng - sLng) < 0.0006) {
        return false;
      }
    }
    return true;
  }

  // 1. Instant local curated search with typo correction & related places (0ms)
  const localMatches = searchDestinationsLocally(trimmed, { lat: biasLat, lng: biasLng });
  for (const item of localMatches) {
    if (isUnique(item.lat, item.lng, item.name)) {
      seenCoords.push([item.lat, item.lng, item.name]);
      results.push({
        ...item,
        source: 'curated',
      });
    }
  }

  const cleanQuery = trimmed.replace(/\s*,\s*/g, ', ').replace(/\s+/g, ' ').trim();
  const hasComma = cleanQuery.includes(',');

  // If local curated database has rich matching results AND not a comma search, return immediately
  if (!hasComma && results.length >= 6) {
    return results;
  }

  // 2. High-Accuracy Fuzzy Geocoding via Photon (OSM / Komoot Elasticsearch)
  // Handles typos, bus stops, flyovers, colleges, and comma-separated places (e.g. 'kanuvai ,coimbatore'),
  // with strict India bounding box & live user GPS bias (0-150ms)
  try {
    const photonCtrl = new AbortController();
    const photonTimeout = setTimeout(() => photonCtrl.abort(), 2500);
    const INDIA_BBOX = '68.7,8.4,97.25,37.6';
    const photonUrl = `https://photon.komoot.io/api/?q=${encodeURIComponent(
      cleanQuery
    )}&limit=10&lang=en&lat=${biasLat}&lon=${biasLng}&bbox=${INDIA_BBOX}`;

    const pRes = await fetch(photonUrl, { signal: signal || photonCtrl.signal });
    clearTimeout(photonTimeout);

    if (pRes.ok) {
      const pData = await pRes.json();
      const features = pData?.features || [];
      for (const f of features) {
        const props = f.properties || {};
        const coords = f.geometry?.coordinates;
        if (coords && coords.length >= 2) {
          const fLat = coords[1];
          const fLng = coords[0];
          const fName = props.name || props.street || props.city || trimmed;

          const addrParts = [
            props.street,
            props.locality,
            props.district || props.suburb,
            props.city || props.town || props.village || props.county,
            props.state,
            props.country,
          ]
            .filter(Boolean)
            .filter((v, i, arr) => v !== arr[i - 1]);

          const cityStr = addrParts.slice(0, 4).join(', ') || 'Tamil Nadu, India';

          const osmVal = (props.osm_value || props.type || '').toLowerCase();
          let classified = 'landmark';
          if (osmVal.includes('bus') || fName.toLowerCase().includes('bus')) {
            classified = 'bus_stand';
          } else if (
            osmVal.includes('station') ||
            fName.toLowerCase().includes('station') ||
            fName.toLowerCase().includes('railway')
          ) {
            classified = 'station';
          } else if (
            ['city', 'town', 'village', 'administrative', 'suburb', 'district'].includes(osmVal)
          ) {
            classified = 'city';
          } else if (
            osmVal.includes('college') ||
            osmVal.includes('university') ||
            fName.toLowerCase().includes('college')
          ) {
            classified = 'college';
          } else if (osmVal.includes('hospital') || fName.toLowerCase().includes('hospital')) {
            classified = 'hospital';
          }

          if (isUnique(fLat, fLng, fName)) {
            seenCoords.push([fLat, fLng, fName]);
            results.push({
              name: fName,
              city: cityStr,
              lat: fLat,
              lng: fLng,
              source: 'photon',
              type: classified,
              isRelated: false,
            });
          }
        }
      }
      if (results.length >= 6) return results;
    }
  } catch (err) {
    if (signal?.aborted) throw err;
  }

  // 2. Try Backend API (fast multi-source geocoder)
  try {
    const backendTimeout = new AbortController();
    const timeoutTimer = setTimeout(() => backendTimeout.abort(), 2000);

    const backendUrl = `${BACKEND_URL}/search-places?q=${encodeURIComponent(
      trimmed
    )}&lat=${biasLat}&lng=${biasLng}&limit=12`;

    const res = await fetch(backendUrl, {
      signal: signal || backendTimeout.signal,
    });
    clearTimeout(timeoutTimer);

    if (res.ok) {
      const data = await res.json();
      if (Array.isArray(data) && data.length > 0) {
        for (const item of data) {
          if (isUnique(item.lat, item.lng, item.name)) {
            seenCoords.push([item.lat, item.lng, item.name]);
            results.push(item);
          }
        }
        if (results.length >= 6) return results;
      }
    }
  } catch (err) {
    if (signal?.aborted) throw err;
  }

  // 3. Client-side Nominatim OpenStreetMap (India prioritized, with fast timeout)
  const normQuery = normalizeQuery(trimmed);
  const searchVariants = [normQuery];
  if (!normQuery.toLowerCase().includes('bus') && !normQuery.toLowerCase().includes('station')) {
    searchVariants.push(`${normQuery} bus stand`);
  }

  for (const v of searchVariants) {
    if (signal?.aborted) return results;
    try {
      const clientCtrl = new AbortController();
      const timer = setTimeout(() => clientCtrl.abort(), 2000);

      const nomUrl = `https://nominatim.openstreetmap.org/search?q=${encodeURIComponent(
        v
      )}&format=json&addressdetails=1&countrycodes=in&limit=6`;

      const res = await fetch(nomUrl, { signal: signal || clientCtrl.signal });
      clearTimeout(timer);

      if (res.ok) {
        const data = await res.json();
        if (Array.isArray(data) && data.length > 0) {
          for (const item of data) {
            const dLat = parseFloat(item.lat);
            const dLng = parseFloat(item.lon);
            const parts = (item.display_name || '').split(',');
            const shortName = parts[0]?.trim() || v;

            if (isUnique(dLat, dLng, shortName)) {
              seenCoords.push([dLat, dLng, shortName]);
              const cityStr =
                parts
                  .slice(1, 4)
                  .map((p) => p.trim())
                  .join(', ') || 'Tamil Nadu';

              const pType = item.type || '';
              let classifiedType = 'landmark';
              if (pType.includes('bus') || shortName.toLowerCase().includes('bus')) {
                classifiedType = 'bus_stand';
              } else if (
                pType.includes('station') ||
                shortName.toLowerCase().includes('station') ||
                shortName.toLowerCase().includes('railway')
              ) {
                classifiedType = 'station';
              } else if (['city', 'town', 'administrative', 'village'].includes(pType)) {
                classifiedType = 'city';
              }

              results.push({
                name: shortName,
                city: cityStr,
                lat: dLat,
                lng: dLng,
                source: 'nominatim',
                type: classifiedType,
                isRelated: false,
              });
            }
          }
        }
      }
    } catch (e) {
      if (signal?.aborted) throw e;
    }

    if (results.length >= 8) break;
  }

  return results;
}


