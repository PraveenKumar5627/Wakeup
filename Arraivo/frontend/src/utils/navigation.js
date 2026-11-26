import { Capacitor, registerPlugin } from '@capacitor/core';

const LocationEnabler = registerPlugin('LocationEnabler');

/**
 * Extracts and validates numeric latitude and longitude from a coordinate object.
 * Supports { lat, lng } and { latitude, longitude }.
 */
export function extractCoordinates(location) {
  if (!location) return null;
  const latVal = location.lat ?? location.latitude;
  const lngVal = location.lng ?? location.longitude;

  if (latVal == null || lngVal == null) return null;

  const lat = Number(latVal);
  const lng = Number(lngVal);

  if (!Number.isFinite(lat) || !Number.isFinite(lng)) return null;
  if (lat < -90 || lat > 90 || lng < -180 || lng > 180) return null;

  return { lat, lng };
}

/**
 * Formats origin coordinates for Google Maps URL.
 */
export function formatOriginParam(origin) {
  const coords = extractCoordinates(origin);
  if (!coords) return '';
  return `${coords.lat},${coords.lng}`;
}

/**
 * Formats destination parameter for Google Maps URL.
 * Prefers exact coordinates if available.
 * If coordinates are unavailable, uses properly encoded place name and address.
 */
export function formatDestinationParam(destination) {
  if (!destination) return '';

  const coords = extractCoordinates(destination);
  if (coords) {
    return `${coords.lat},${coords.lng}`;
  }

  const name = (destination.name || '').trim();
  const address = (destination.address || destination.city || '').trim();

  let queryText = name;
  if (name && address && !name.toLowerCase().includes(address.toLowerCase())) {
    queryText = `${name}, ${address}`;
  } else if (!name && address) {
    queryText = address;
  }

  return encodeURIComponent(queryText);
}

/**
 * Builds the official cross-platform Google Maps Directions URL in driving mode.
 * https://www.google.com/maps/dir/?api=1&origin=LAT,LNG&destination=DEST&travelmode=driving
 */
export function buildGoogleMapsDirectionsUrl(origin, destination) {
  const originParam = formatOriginParam(origin);
  const destParam = formatDestinationParam(destination);

  if (!originParam && !destParam) {
    return 'https://www.google.com/maps';
  }

  if (!originParam) {
    return buildGoogleMapsSearchUrl(destination);
  }

  return `https://www.google.com/maps/dir/?api=1&origin=${originParam}&destination=${destParam}&travelmode=driving`;
}

/**
 * Builds the official Google Maps Search / Location URL centered on the destination.
 * https://www.google.com/maps/search/?api=1&query=DEST
 */
export function buildGoogleMapsSearchUrl(destination) {
  const destParam = formatDestinationParam(destination);
  if (!destParam) {
    return 'https://www.google.com/maps';
  }
  return `https://www.google.com/maps/search/?api=1&query=${destParam}`;
}

/**
 * Opens a Google Maps URL.
 * On Android, attempts to open the installed Google Maps app first via native Intent.
 * If Google Maps app is not installed or on web, opens via standard browser.
 */
export async function openGoogleMapsUrl(url) {
  if (!url) {
    throw new Error('Google Maps URL is required');
  }

  // 1. If running natively in Capacitor Android, call native Intent bridge
  if (Capacitor.isNativePlatform()) {
    try {
      if (LocationEnabler && typeof LocationEnabler.openGoogleMaps === 'function') {
        const res = await LocationEnabler.openGoogleMaps({ url });
        if (res?.opened) {
          return { success: true, target: res.target || 'app' };
        }
      }
    } catch (nativeErr) {
      console.warn('[navigation] Native openGoogleMaps call failed, falling back to browser:', nativeErr);
    }
  }

  // 2. Browser fallback (Desktop, mobile browser, or Capacitor fallback)
  if (typeof window !== 'undefined') {
    try {
      const newTab = window.open(url, '_blank', 'noopener,noreferrer');
      if (!newTab && window.location) {
        window.location.href = url;
      }
      return { success: true, target: 'browser' };
    } catch (browserErr) {
      if (window.location) {
        window.location.href = url;
        return { success: true, target: 'browser' };
      }
      throw browserErr;
    }
  }

  return { success: false, target: 'none' };
}

/**
 * Opens Google Maps showing driving route from current origin to selected destination.
 */
export async function openGoogleMapsRoute({ origin, destination }) {
  const url = buildGoogleMapsDirectionsUrl(origin, destination);
  return await openGoogleMapsUrl(url);
}

/**
 * Opens Google Maps centered on the selected destination.
 */
export async function openGoogleMapsDestination({ destination }) {
  const url = buildGoogleMapsSearchUrl(destination);
  return await openGoogleMapsUrl(url);
}
