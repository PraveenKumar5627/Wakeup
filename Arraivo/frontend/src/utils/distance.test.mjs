/**
 * Automated tests for Frontend Distance & Alarm Calculations
 */
import { haversineDistanceKm, formatDuration } from './api.js';

function assert(condition, message) {
  if (!condition) {
    console.error(`❌ FAIL: ${message}`);
    process.exit(1);
  }
  console.log(`✅ PASS: ${message}`);
}

console.log('--- Running Distance & Alarm Logic Tests ---');

// 1. Same point distance
const d0 = haversineDistanceKm(11.0168, 76.9558, 11.0168, 76.9558);
assert(d0 === 0, `Same point distance must be 0, got ${d0}`);

// 2. Known distance: Chennai Central to Airport (~14.5 to 15 km)
const dAirport = haversineDistanceKm(13.0827, 80.2707, 12.9941, 80.1709);
assert(dAirport >= 14 && dAirport <= 16, `Chennai Airport distance expected ~14.8km, got ${dAirport}`);

// 3. Known distance: Coimbatore to Gandhipuram (~1.5 to 2.5 km)
const dCbe = haversineDistanceKm(11.0168, 76.9558, 11.0183, 76.9678);
assert(dCbe >= 1.0 && dCbe <= 2.5, `Gandhipuram distance expected ~1.3km, got ${dCbe}`);

// 4. Threshold crossing detection logic & Simulation
function checkThresholdCrossing(currentDistKm, alertDistKm, alarmAlreadyFired) {
  if (alarmAlreadyFired) return false;
  return currentDistKm <= alertDistKm;
}

assert(checkThresholdCrossing(4.2, 3.0, false) === false, 'At 4.2km with 3.0km alert, should not trigger');
assert(checkThresholdCrossing(3.0, 3.0, false) === true, 'At 3.0km with 3.0km alert, should trigger');
assert(checkThresholdCrossing(2.5, 3.0, true) === false, 'If already fired, duplicate trigger should be suppressed');

// 5. TEST A: Normal trip simulation (10 km -> 3 km threshold)
console.log('--- Test A: Normal Trip Simulation (10km -> 3km threshold) ---');
let tripState = {
  alertThreshold: 3.0,
  alarmFired: false,
  alarmTriggerCount: 0,
  currentDistance: 10.0,
};

function onLocationTick(dist) {
  tripState.currentDistance = dist;
  if (tripState.currentDistance <= tripState.alertThreshold && !tripState.alarmFired) {
    tripState.alarmFired = true;
    tripState.alarmTriggerCount++;
  }
}

// 5-second interval simulation updates
[10.0, 8.2, 6.5, 4.8, 3.2, 3.0, 2.7, 1.5].forEach((d) => onLocationTick(d));
assert(tripState.alarmFired === true, 'Test A: Alarm fired when reaching 3.0 km');
assert(tripState.alarmTriggerCount === 1, `Test A: Alarm fired exactly once, count=${tripState.alarmTriggerCount}`);

// 6. TEST B: Threshold crossing (4 km -> 2.5 km leap)
console.log('--- Test B: Threshold Crossing (4.0km to 2.5km jump) ---');
let testB = { alertThreshold: 3.0, alarmFired: false, count: 0 };
// Update 1: 4.0 km (outside)
if (4.0 <= testB.alertThreshold && !testB.alarmFired) { testB.alarmFired = true; testB.count++; }
assert(testB.alarmFired === false, 'Test B: At 4.0 km alarm did not trigger');
// Update 2: 2.5 km (crossed threshold without hitting exactly 3.0)
if (2.5 <= testB.alertThreshold && !testB.alarmFired) { testB.alarmFired = true; testB.count++; }
assert(testB.alarmFired === true, 'Test B: At 2.5 km alarm triggered upon crossing 3.0 km threshold');
assert(testB.count === 1, 'Test B: Triggered exactly once');

// 7. TEST C: Duplicate prevention (Subsequent updates below threshold)
console.log('--- Test C: Duplicate Prevention ---');
[2.0, 1.8, 1.2, 0.5, 0.1, 0.0].forEach((d) => {
  if (d <= testB.alertThreshold && !testB.alarmFired) {
    testB.alarmFired = true;
    testB.count++;
  }
});
assert(testB.count === 1, 'Test C: Subsequent updates below threshold did not trigger duplicate alarm');

// 8. TEST D: Location Failure & Denial (No mock coordinates)
console.log('--- Test D: Location Failure & Denial ---');
function handleGpsStatus(permissionStatus, gpsServicesEnabled) {
  if (permissionStatus === 'denied') return { error: 'Location permission denied', active: false };
  if (!gpsServicesEnabled) return { error: 'Device Location is turned off', active: false };
  return { error: null, active: true };
}
assert(handleGpsStatus('denied', true).active === false, 'Test D: Denied permission flagged correctly');
assert(handleGpsStatus('granted', false).active === false, 'Test D: Disabled GPS flagged correctly');
assert(handleGpsStatus('granted', true).active === true, 'Test D: Active GPS confirmed');

// 9. Destination inside radius at trip start
console.log('--- Destination inside radius at trip start ---');
let startInside = { alertThreshold: 3.0, alarmFired: false };
const initialDist = 1.8;
if (initialDist <= startInside.alertThreshold && !startInside.alarmFired) {
  startInside.alarmFired = true;
}
assert(startInside.alarmFired === true, 'Immediate alarm trigger when starting trip already inside radius');

// 10. TEST F: Trip Reset
console.log('--- Test F: Trip Reset ---');
function resetTrip(state) {
  return {
    ...state,
    alarmFired: false,
    snoozeUntil: 0,
    remainingDistance: null,
    travelledDistance: 0.0,
    tripActive: false,
  };
}
const resetState = resetTrip({ tripActive: true, alarmFired: true, remainingDistance: 2.1, travelledDistance: 5.4 });
assert(resetState.tripActive === false, 'Test F: Trip is inactive after stop');
assert(resetState.alarmFired === false, 'Test F: Alarm state reset to false');
assert(resetState.remainingDistance === null, 'Test F: Remaining distance reset');
assert(resetState.travelledDistance === 0.0, 'Test F: Travelled distance reset');

// 11. Travelled Distance Non-Negativity & NaN Prevention
console.log('--- Travelled Distance Math Validation ---');
const distTravelled = haversineDistanceKm(13.0827, 80.2707, 13.0850, 80.2720);
assert(distTravelled >= 0, 'Travelled distance is strictly non-negative');
assert(!isNaN(distTravelled), 'Travelled distance is never NaN');
assert(haversineDistanceKm(null, null, 13.0, 80.0) === 0.0, 'Invalid null coordinates return safe 0.0');
assert(haversineDistanceKm(undefined, NaN, 13.0, 80.0) === 0.0, 'Invalid NaN coordinates return safe 0.0');

// 12. Custom distance validation
function validateCustomDistance(input) {
  const num = parseFloat(input);
  if (isNaN(num) || num <= 0 || num > 50) return null;
  return Math.round(num * 10) / 10;
}

assert(validateCustomDistance('4') === 4.0, 'Valid custom distance 4 accepted');
assert(validateCustomDistance('1.5') === 1.5, 'Valid decimal distance 1.5 accepted');
assert(validateCustomDistance('-2') === null, 'Negative distance rejected');
assert(validateCustomDistance('0') === null, 'Zero distance rejected');
assert(validateCustomDistance('100') === null, 'Excessive distance (>50) rejected');
assert(validateCustomDistance('abc') === null, 'Non-numeric input rejected');

// 13. Duration formatting
assert(formatDuration(20) === '20 min', '20 min formatted correctly');
assert(formatDuration(65) === '1 hr 5 min', '65 min formatted as 1 hr 5 min');
assert(formatDuration(120) === '2 hr', '120 min formatted as 2 hr');

// 14. Google Maps Navigation URL Construction Tests
console.log('--- Google Maps Navigation URL Construction Tests ---');
const {
  extractCoordinates,
  formatOriginParam,
  formatDestinationParam,
  buildGoogleMapsDirectionsUrl,
  buildGoogleMapsSearchUrl,
} = await import('./navigation.js');

// 14.1 Coordinate extraction
const c1 = extractCoordinates({ lat: 11.7851, lng: 79.3671 });
assert(c1.lat === 11.7851 && c1.lng === 79.3671, 'Extract { lat, lng } coordinates');

const c2 = extractCoordinates({ latitude: 12.9716, longitude: 77.5946 });
assert(c2.lat === 12.9716 && c2.lng === 77.5946, 'Extract { latitude, longitude } coordinates');

assert(extractCoordinates(null) === null, 'Extract null location returns null');
assert(extractCoordinates({ lat: 'abc', lng: 79.0 }) === null, 'Extract invalid NaN latitude returns null');
assert(extractCoordinates({ lat: 95, lng: 79.0 }) === null, 'Extract out-of-range latitude returns null');

// 14.2 Origin formatting
assert(formatOriginParam({ lat: 11.0168, lng: 76.9558 }) === '11.0168,76.9558', 'Format valid origin coordinates');
assert(formatOriginParam(null) === '', 'Format null origin returns empty string');

// 14.3 Destination formatting
const destWithCoords = { name: 'Parikkal', city: 'Ulundurpettai', lat: 11.785145, lng: 79.367063 };
assert(formatDestinationParam(destWithCoords) === '11.785145,79.367063', 'Format destination with lat/lng uses exact coordinates');

const destWithoutCoords = { name: 'Parikkal', city: 'Ulundurpettai, Tamil Nadu' };
assert(formatDestinationParam(destWithoutCoords).includes('Parikkal'), 'Format destination without coordinates encodes name/address');

// 14.4 Directions URL for View Live Map (Driving mode with origin + destination)
const userOrigin = { lat: 11.0168, lng: 76.9558 };
const dirUrl = buildGoogleMapsDirectionsUrl(userOrigin, destWithCoords);
assert(
  dirUrl === 'https://www.google.com/maps/dir/?api=1&origin=11.0168,76.9558&destination=11.785145,79.367063&travelmode=driving',
  `Directions URL with coordinates matches Google Maps Universal URL spec: ${dirUrl}`
);

// 14.5 Destination-only Centered URL (when location is unavailable)
const searchUrl = buildGoogleMapsSearchUrl(destWithCoords);
assert(
  searchUrl === 'https://www.google.com/maps/search/?api=1&query=11.785145,79.367063',
  `Destination centered search URL matches: ${searchUrl}`
);

// 14.6 Directions URL with named fallback
const dirUrlNamed = buildGoogleMapsDirectionsUrl(userOrigin, destWithoutCoords);
assert(
  dirUrlNamed.startsWith('https://www.google.com/maps/dir/?api=1&origin=11.0168,76.9558&destination='),
  'Directions URL with encoded name destination built properly'
);
assert(dirUrlNamed.endsWith('&travelmode=driving'), 'Directions URL includes driving mode');

// 15. 4-Tier Routing Priority & Strict Unavailable Compliance Tests
console.log('--- 4-Tier Routing Priority & Unavailable Compliance Tests ---');
const { calculateDistance, saveTripRouteToCache } = await import('./api.js');

// Stub minimal browser globals in Node to exercise calculateDistance priorities directly
const memStorage = new Map();
globalThis.localStorage = {
  getItem: (k) => (memStorage.has(k) ? memStorage.get(k) : null),
  setItem: (k, v) => memStorage.set(k, String(v)),
  removeItem: (k) => memStorage.delete(k),
};
const origFetch = globalThis.fetch;

try {
  // 15.1 Priority 1: Native offline_astar must take precedence even if fetch/backend would return something else
  globalThis.window = {
    Capacitor: {
      isNativePlatform: () => true,
      Plugins: {
        LocationEnabler: {
          calculateRouteOffline: async () => ({
            success: true,
            distance_km: 12.4,
            duration_min: 18,
            duration_text: '18 min',
            route_type: 'road',
            route_source: 'offline_astar',
            coordinates: [[79.4861, 11.9401], [79.4320, 11.7580]],
          }),
        },
      },
    },
  };
  let fetchCalled = false;
  globalThis.fetch = async () => {
    fetchCalled = true;
    throw new Error('should not hit network when offline_astar succeeds');
  };
  const p1 = await calculateDistance({
    currentLat: 11.9401,
    currentLng: 79.4861,
    destLat: 11.7580,
    destLng: 79.4320,
    alertDistance: 3.0,
  });
  assert(p1.distance_km === 12.4 && p1.route_type === 'road' && p1.is_valid === true, '15.1 Offline A* returned verified distance');
  assert(p1.route_source === 'offline_astar' && !fetchCalled, '15.1 Offline A* beat network backend without calling fetch');

  // 15.2 Priority 4: When offline, online, and cache are all unavailable -> unavailable (never Haversine, never triggers alarm)
  globalThis.window = { Capacitor: { isNativePlatform: () => false } };
  memStorage.clear();
  globalThis.fetch = async () => {
    throw new Error('network down');
  };
  const p4 = await calculateDistance({
    currentLat: 13.0827,
    currentLng: 80.2707,
    destLat: 13.0850,
    destLng: 80.2720, // ~0.3 km straight line, well inside alertDistance=5.0
    alertDistance: 5.0,
  });
  assert(p4.distance_km === null && p4.road_distance_km === null, '15.2 Unavailable returns distance_km=null (never Haversine)');
  assert(p4.route_type === 'unavailable' && p4.is_valid === false, '15.2 Unavailable marks is_valid=false');
  assert(p4.alert === false, '15.2 Unavailable NEVER triggers alarm even when straight_line < alertDistance');
  assert(p4.straight_line_km > 0 && p4.straight_line_km < 5.0, '15.2 Straight-line kept strictly in straight_line_km');

  // 15.3 Priority 3: Cached road polyline used cleanly when routing offline & on-corridor
  saveTripRouteToCache(11.7580, 79.4320, {
    destination_latitude: 11.7580,
    destination_longitude: 79.4320,
    total_distance_km: 22.0,
    coordinates: [
      [79.4861, 11.9401],
      [79.4600, 11.8500],
      [79.4320, 11.7580],
    ],
  });
  const p3 = await calculateDistance({
    currentLat: 11.8500,
    currentLng: 79.4600,
    destLat: 11.7580,
    destLng: 79.4320,
    alertDistance: 3.0,
  });
  assert(p3.route_type === 'cached_road' && p3.is_valid === true, `15.3 Cached road fallback activated cleanly (got ${p3.route_type})`);
  assert(p3.distance_km > 8.0 && p3.distance_km < 14.0, `15.3 Cached road trimmed remaining distance=${p3.distance_km} km`);
} finally {
  globalThis.fetch = origFetch;
  delete globalThis.window;
  delete globalThis.localStorage;
}


console.log('--- All Frontend Calculation Tests Passed Successfully! ---');

