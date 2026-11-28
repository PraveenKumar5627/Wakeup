import React, { useEffect, useRef, useState } from 'react';
import StatusBar from '../components/StatusBar';
import appLogo from '../assets/ic_launcher_round.png';
import {
  MapPin,
  Route,
  Bell,
  Settings,
  ChevronRight,
  Crosshair,
  Clock,
  Info,
  Bus,
  Compass,
  Square,
  Play,
  RotateCcw,
  X,
  Map,
  Sun,
  Moon,
} from 'lucide-react';
import {
  openGoogleMapsRoute,
  openGoogleMapsDestination,
  extractCoordinates,
} from '../utils/navigation';

export default function ActiveTripScreen({
  destination,
  alertDistanceKm = 3,
  currentLocation,
  remainingDistanceKm,
  initialDistanceKm,
  travelledDistanceKm = 0.0,
  routeDetails = {},
  gpsError = null,
  lastUpdatedTime = null,
  isSimulating = false,
  onToggleSimulate,
  onStopTrip,
  onOpenSettings,
  onSnooze,
  theme = 'light',
  onToggleTheme,
  onGetLocation,
}) {
  const [confirmStopOpen, setConfirmStopOpen] = useState(false);
  const [showLiveMap, setShowLiveMap] = useState(false);
  const [navErrorModal, setNavErrorModal] = useState(null);
  const [isOpeningMap, setIsOpeningMap] = useState(false);
  const [relativeUpdateText, setRelativeUpdateText] = useState('Just now');

  const mapContainerRef = useRef(null);
  const mapInstanceRef = useRef(null);
  const markerDestRef = useRef(null);
  const markerUserRef = useRef(null);
  const routePolylineRef = useRef(null);

  const destName = destination?.name || 'Destination';
  const destCity = destination?.city || 'Tamil Nadu';

  // Present remaining distance (decreases as user gets closer: e.g. 165 -> 150 -> 100 -> 50 -> 0)
  const isUnavailable = routeDetails?.routeType === 'unavailable';
  const remDist = remainingDistanceKm != null && Number.isFinite(remainingDistanceKm)
    ? Math.max(0, remainingDistanceKm)
    : null;
  const displayRemDist = remDist !== null
    ? (remDist < 10 ? remDist.toFixed(1) : Math.round(remDist).toString())
    : (!isUnavailable && initialDistanceKm != null
        ? (initialDistanceKm < 10 ? initialDistanceKm.toFixed(1) : Math.round(initialDistanceKm).toString())
        : '--');

  // Total journey distance established at start (never less than remaining distance)
  const initDist = Math.max(initialDistanceKm || 0, remDist || 0);

  // Distance Travelled: calculated using trip starting coordinates and current GPS coordinates
  const distanceTravelled = travelledDistanceKm != null && Number.isFinite(travelledDistanceKm)
    ? Math.max(0, travelledDistanceKm)
    : (initDist > 0 && remDist !== null ? Math.max(0, initDist - remDist) : 0.0);
  const displayTravelled = distanceTravelled < 10 ? distanceTravelled.toFixed(1) : Math.round(distanceTravelled).toString();

  // Circular gauge progress percentage (0% at trip start, fills to 100% on arrival)
  const totalTripSpan = Math.max(initDist, distanceTravelled + (remDist || 0));
  const progressPercent = totalTripSpan > 0
    ? Math.min(100, Math.max(0, Math.round((distanceTravelled / totalTripSpan) * 100)))
    : 0;

  // Circular gauge circumference (radius = 46)
  const radius = 46;
  const circumference = 2 * Math.PI * radius;
  // Circular offset: 0% progress -> strokeDashoffset = circumference; 100% -> 0
  const strokeDashoffset = circumference - (progressPercent / 100) * circumference;

  // Calculate ETA clock string
  const formatETA = () => {
    if (isUnavailable && remDist === null && !routeDetails?.durationMin) {
      return 'Unavailable';
    }
    const mins = routeDetails?.durationMin || Math.round(((remDist != null ? remDist : initialDistanceKm) || 30) * 2.1);
    const arrival = new Date(Date.now() + mins * 60000);
    let h = arrival.getHours();
    const m = arrival.getMinutes().toString().padStart(2, '0');
    const ampm = h >= 12 ? 'PM' : 'AM';
    h = h % 12 || 12;
    return `${h}:${m} ${ampm}`;
  };

  const etaText = formatETA();

  // Track last update text using authentic device GPS timestamp
  useEffect(() => {
    if (lastUpdatedTime) {
      setRelativeUpdateText(lastUpdatedTime);
      return;
    }
    setRelativeUpdateText('Just now');
    const t = setInterval(() => {
      setRelativeUpdateText('1 min ago');
    }, 60000);
    return () => clearInterval(t);
  }, [currentLocation, lastUpdatedTime]);

  // Leaflet map setup for expandable live map
  useEffect(() => {
    if (!showLiveMap || !window.L || !mapContainerRef.current) return;

    const destLat = destination?.lat || 11.7851;
    const destLng = destination?.lng || 79.3671;
    const userLat = currentLocation?.lat;
    const userLng = currentLocation?.lng;

    if (!mapInstanceRef.current) {
      const centerCoords = userLat && userLng ? [userLat, userLng] : [destLat, destLng];
      const map = window.L.map(mapContainerRef.current, {
        zoomControl: false,
        attributionControl: false,
      }).setView(centerCoords, 12);
      mapInstanceRef.current = map;

      window.L.tileLayer('https://{s}.google.com/vt/lyrs=m&x={x}&y={y}&z={z}', {
        maxZoom: 20,
        subdomains: ['mt0', 'mt1', 'mt2', 'mt3'],
        attribution: '© Google Maps',
      }).addTo(map);

      // Destination pin
      const destIcon = window.L.divIcon({
        className: 'dest-custom-pin',
        html: `<div style="background:#1E6BFF;border:3px solid #FFFFFF;border-radius:50%;width:34px;height:34px;display:flex;align-items:center;justify-content:center;box-shadow:0 4px 14px rgba(30,107,255,0.45);"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#FFFFFF" stroke-width="2.5"><path d="M21 10c0 7-9 13-9 13s-9-6-9-13a9 9 0 0 1 18 0z"></path><circle cx="12" cy="10" r="3"></circle></svg></div>`,
        iconSize: [34, 34],
        iconAnchor: [17, 17],
      });
      markerDestRef.current = window.L.marker([destLat, destLng], { icon: destIcon }).addTo(map);

      // User live puck (if coordinates available)
      if (userLat && userLng) {
        const userIcon = window.L.divIcon({
          className: 'user-custom-puck',
          html: `<div style="background:#10B981;border:3px solid #FFFFFF;border-radius:50%;width:22px;height:22px;box-shadow:0 0 16px rgba(16,185,129,0.8);"></div>`,
          iconSize: [22, 22],
          iconAnchor: [11, 11],
        });
        markerUserRef.current = window.L.marker([userLat, userLng], { icon: userIcon }).addTo(map);

        routePolylineRef.current = window.L.polyline(
          [
            [userLat, userLng],
            [destLat, destLng],
          ],
          { color: '#1E6BFF', weight: 4.5, opacity: 0.9, dashArray: '6, 8' }
        ).addTo(map);
      }

      setTimeout(() => {
        if (mapInstanceRef.current) {
          mapInstanceRef.current.invalidateSize();
          if (userLat && userLng) {
            const bounds = window.L.latLngBounds([
              [userLat, userLng],
              [destLat, destLng],
            ]);
            mapInstanceRef.current.fitBounds(bounds, { padding: [40, 40] });
          }
        }
      }, 100);
    } else {
      if (userLat && userLng) {
        if (markerUserRef.current) {
          markerUserRef.current.setLatLng([userLat, userLng]);
        } else {
          const userIcon = window.L.divIcon({
            className: 'user-custom-puck',
            html: `<div style="background:#10B981;border:3px solid #FFFFFF;border-radius:50%;width:22px;height:22px;box-shadow:0 0 16px rgba(16,185,129,0.8);"></div>`,
            iconSize: [22, 22],
            iconAnchor: [11, 11],
          });
          markerUserRef.current = window.L.marker([userLat, userLng], { icon: userIcon }).addTo(mapInstanceRef.current);
        }

        if (routePolylineRef.current) {
          routePolylineRef.current.setLatLngs([
            [userLat, userLng],
            [destLat, destLng],
          ]);
        } else {
          routePolylineRef.current = window.L.polyline(
            [
              [userLat, userLng],
              [destLat, destLng],
            ],
            { color: '#1E6BFF', weight: 4.5, opacity: 0.9, dashArray: '6, 8' }
          ).addTo(mapInstanceRef.current);
        }
      }
    }
  }, [showLiveMap, currentLocation, destination]);

  // ── Google Maps Live Navigation Handlers ────────────────────────────────
  const handleViewLiveMapClick = async () => {
    if (isOpeningMap) return;
    setIsOpeningMap(true);
    try {
      if (!destination || (!destination.lat && !destination.latitude && !destination.name)) {
        setNavErrorModal({
          title: 'Destination Missing',
          message: 'No valid destination was found for this trip.',
        });
        return;
      }

      // Check for offline state
      if (typeof navigator !== 'undefined' && navigator.onLine === false) {
        setNavErrorModal({
          title: 'No Internet Connection',
          message: 'An active internet connection is recommended to compute live Google Maps navigation. Would you like to proceed anyway?',
          canFallback: true,
          actionLabel: 'Open Maps',
          onAction: () => {
            setNavErrorModal(null);
            openGoogleMapsRoute({
              origin: currentLocation,
              destination,
            }).catch(() => {});
          },
        });
        return;
      }

      // Check for explicit GPS error states
      if (gpsError) {
        const errLower = gpsError.toLowerCase();
        if (errLower.includes('denied') || errLower.includes('permission')) {
          setNavErrorModal({
            title: 'Location Permission Needed',
            message: 'Location access is required to build the live navigation route from your current location. You can view the destination directly on Google Maps.',
            canFallback: true,
            actionLabel: 'View Destination',
            onAction: () => {
              setNavErrorModal(null);
              openGoogleMapsDestination({ destination }).catch(() => {});
            },
          });
          return;
        }
        if (errLower.includes('disabled') || errLower.includes('services')) {
          setNavErrorModal({
            title: 'Location Services Disabled',
            message: 'Device location is turned off. Please enable GPS in device settings, or view the destination directly on Google Maps.',
            canFallback: true,
            actionLabel: 'View Destination',
            onAction: () => {
              setNavErrorModal(null);
              openGoogleMapsDestination({ destination }).catch(() => {});
            },
          });
          return;
        }
      }

      // 1. Retrieve the user's actual, latest GPS location
      let loc = currentLocation;
      if (onGetLocation) {
        try {
          const fresh = await onGetLocation({ force: false });
          if (fresh && (fresh.lat != null || fresh.latitude != null)) {
            loc = fresh;
          }
        } catch (e) {
          console.warn('[ActiveTripScreen] Live GPS retrieval notice:', e);
        }
      }

      const coords = extractCoordinates(loc);

      if (!coords) {
        // Location could not be retrieved within timeout or unavailable
        setNavErrorModal({
          title: 'Location Unavailable',
          message: 'Unable to retrieve your current GPS coordinates. Would you like to view the destination on Google Maps instead?',
          canFallback: true,
          actionLabel: 'View Destination',
          onAction: () => {
            setNavErrorModal(null);
            openGoogleMapsDestination({ destination }).catch(() => {});
          },
        });
        return;
      }

      // 2 & 3. Open Google Maps with current location as origin and selected destination as endpoint in driving mode
      await openGoogleMapsRoute({
        origin: coords,
        destination,
      });
    } catch (err) {
      console.error('[ActiveTripScreen] Error launching live map:', err);
      setNavErrorModal({
        title: 'Google Maps Unavailable',
        message: 'Could not open Google Maps: ' + (err?.message || 'Please check that Google Maps or a browser is available.'),
      });
    } finally {
      setIsOpeningMap(false);
    }
  };

  const handleDestinationCardClick = async () => {
    try {
      if (!destination || (!destination.lat && !destination.latitude && !destination.name)) {
        setNavErrorModal({
          title: 'Destination Missing',
          message: 'No destination was selected for this trip.',
        });
        return;
      }

      // 1. Check if current GPS location is available or can be retrieved
      let loc = currentLocation;
      if (!loc && onGetLocation) {
        try {
          const fresh = await onGetLocation({ force: false });
          if (fresh && (fresh.lat != null || fresh.latitude != null)) {
            loc = fresh;
          }
        } catch (_) {}
      }

      const coords = extractCoordinates(loc);

      if (coords) {
        // 2. If current location is available, show route to destination
        await openGoogleMapsRoute({
          origin: coords,
          destination,
        });
      } else {
        // 3. If current location is unavailable, open Google Maps centered on destination
        await openGoogleMapsDestination({
          destination,
        });
      }
    } catch (err) {
      console.error('[ActiveTripScreen] Error opening destination in map:', err);
      setNavErrorModal({
        title: 'Map Error',
        message: 'Could not open destination in Google Maps: ' + (err?.message || 'Please check Google Maps or browser.'),
      });
    }
  };

  return (
    <div className="screen-container arraivo-white-blue-screen">
      <StatusBar theme="light" />

      {/* Top Header Bar: Arraivo Logo + Title + Alarm Pill + Settings */}
      <header className="arraivo-light-topbar">
        <div className="arraivo-header-left">
          <div className="arraivo-logo-circle">
            <img
              src={appLogo}
              alt="Arraivo Logo"
              className="arraivo-logo-img"
            />
          </div>
          <div className="arraivo-brand-text">
            <h1 className="arraivo-app-name">Arraivo</h1>
            <p className="arraivo-app-motto">Travel Smart. Arrive Safe.</p>
          </div>
        </div>

        <div className="arraivo-header-right">
          <div className="arraivo-alarm-badge-pill">
            <Bell size={13} className="text-blue-600 fill-blue-600" />
            <span>{alertDistanceKm} km alarm</span>
          </div>
          {onToggleTheme && (
            <button
              type="button"
              className="arraivo-top-settings-btn theme-toggle-btn"
              onClick={onToggleTheme}
              title={theme === 'dark' ? 'Switch to Light Mode' : 'Switch to Dark Mode'}
              aria-label="Toggle theme"
            >
              {theme === 'dark' ? (
                <Sun size={18} className="theme-icon-sun" />
              ) : (
                <Moon size={18} className="theme-icon-moon" />
              )}
            </button>
          )}
          <button
            type="button"
            className="arraivo-top-settings-btn"
            onClick={onOpenSettings}
            title="Open Application Settings"
            aria-label="Settings"
          >
            <Settings size={18} />
          </button>
        </div>
      </header>

      {/* Main Content */}
      <div className="arraivo-screen-content">
        {/* Destination Card */}
        <div
          className="arraivo-dest-card-clean"
          onClick={handleDestinationCardClick}
          title="Click to view destination or route on Google Maps"
          role="button"
          tabIndex={0}
          onKeyDown={(e) => {
            if (e.key === 'Enter' || e.key === ' ') {
              e.preventDefault();
              handleDestinationCardClick();
            }
          }}
        >
          <div className="dest-pin-badge">
            <MapPin size={22} className="text-blue-600" />
          </div>

          <div className="dest-text-column">
            <h2 className="dest-title-text">{destName}</h2>
            <p className="dest-location-sub">{destCity}</p>
          </div>

          <div
            className="dest-chevron-box"
            onClick={(e) => {
              e.stopPropagation();
              handleDestinationCardClick();
            }}
            title="Open in Google Maps"
            role="button"
            tabIndex={0}
          >
            <ChevronRight size={20} className="text-slate-400" />
          </div>
        </div>

        {/* 3-Column Metrics Panel */}
        <div className="arraivo-metrics-panel">
          {/* Col 1: Alarm Distance */}
          <div className="metric-column">
            <div className="metric-icon-circle">
              <Crosshair size={18} className="text-blue-600" />
            </div>
            <div className="metric-number-val">{alertDistanceKm} km</div>
            <div className="metric-caption-label">Alarm Distance</div>
          </div>

          <div className="metrics-column-separator" />

          {/* Col 2: Road / Direct Distance (Actual remaining distance from present location) */}
          <div className="metric-column">
            <div className="metric-icon-circle">
              <Route size={18} className="text-blue-600" />
            </div>
            <div className="metric-number-val">{displayRemDist} km</div>
            <div className="metric-caption-label flex items-center justify-center gap-1">
              <span>{routeDetails?.routeType === 'straight_line' ? 'Direct Distance' : 'Road Distance'}</span>
              <Info size={11} className="opacity-70" />
            </div>
          </div>

          <div className="metrics-column-separator" />

          {/* Col 3: ETA */}
          <div className="metric-column">
            <div className="metric-icon-circle">
              <Clock size={18} className="text-blue-600" />
            </div>
            <div className="metric-number-val">{etaText}</div>
            <div className="metric-caption-label flex items-center justify-center gap-1">
              <span>ETA</span>
              <Info size={11} className="opacity-70" />
            </div>
          </div>
        </div>

        {/* Main Status Card: Circular Progress Ring (Distance Travelled) & Traveling Info */}
        <div className="arraivo-status-card">
          <div className="status-card-body">
            {/* Left: Circular Donut Gauge showing Distance Travelled (starts at 0 km) */}
            <div className="gauge-donut-wrapper">
              <svg className="gauge-donut-svg" viewBox="0 0 110 110">
                {/* Background track circle */}
                <circle
                  cx="55"
                  cy="55"
                  r={radius}
                  className="gauge-circle-track"
                />
                {/* Active progress arc filling up as user travels */}
                <circle
                  cx="55"
                  cy="55"
                  r={radius}
                  className="gauge-circle-arc"
                  style={{
                    strokeDasharray: circumference,
                    strokeDashoffset: strokeDashoffset,
                  }}
                />
              </svg>

              <div className="gauge-center-content">
                <span className="gauge-center-km">{displayTravelled} km</span>
                <span className="gauge-center-sub">travelled</span>
              </div>
            </div>

            {/* Right: Traveling Status Info */}
            <div className="gauge-info-column">
              <div className="transit-vehicle-badge">
                <Bus size={22} className="text-blue-600" />
              </div>

              <div className="traveling-to-label">Traveling to</div>
              <h3 className="traveling-dest-title">{destName}</h3>

              <div className="status-live-pill">
                <span className="live-pulsing-dot" />
                <span>
                  {(() => {
                    if (gpsError) {
                      const errLower = gpsError.toLowerCase();
                      if (errLower.includes('denied') || errLower.includes('permission')) {
                        return 'GPS Denied';
                      }
                      if (errLower.includes('disabled') || errLower.includes('services')) {
                        return 'GPS Disabled';
                      }
                      if (errLower.includes('timeout')) {
                        return 'GPS Timeout';
                      }
                      return 'GPS Reconnecting';
                    }
                    if (!currentLocation) {
                      return 'Acquiring GPS...';
                    }
                    return 'GPS Active';
                  })()}
                </span>
              </div>

              <div className="last-update-row">
                <Compass size={13} className="text-slate-400" />
                <span>Last update • {relativeUpdateText}</span>
              </div>
            </div>
          </div>
        </div>

        {/* Inspirational Journey Banner */}
        <div className="arraivo-quote-card">
          <div className="quote-left-wrap">
            <div className="quote-mountain-icon">
              <svg viewBox="0 0 48 32" className="w-full h-full">
                <polygon
                  points="4,28 18,8 32,28"
                  fill="none"
                  stroke="#1E6BFF"
                  strokeWidth="2.2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
                <polygon
                  points="24,28 36,12 46,28"
                  fill="none"
                  stroke="#1E6BFF"
                  strokeWidth="1.8"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  opacity="0.8"
                />
              </svg>
            </div>
            <p className="quote-body-text">“Great journeys begin with a single step.”</p>
          </div>

          <div className="quote-badge-right">
            <div className="neon-keep-going-badge">
              <span className="keep-going-text">Keep<br />Going</span>
            </div>
          </div>
        </div>

        {/* Action Buttons: Stop Trip & Snooze */}
        <div className="arraivo-action-buttons-group">
          <button
            id="btn-stop-trip"
            type="button"
            className="btn-arraivo-stop-trip"
            onClick={() => setConfirmStopOpen(true)}
          >
            <Square size={16} className="fill-current" />
            <span>Stop Trip</span>
          </button>

          <button
            id="btn-snooze-action"
            type="button"
            className="btn-arraivo-snooze"
            onClick={onSnooze || (() => setConfirmStopOpen(true))}
          >
            <Bell size={16} />
            <span>Snooze (5 min)</span>
          </button>
        </div>

        {/* Secondary controls: View Live Map & Simulator */}
        <div className="arraivo-secondary-links-row">
          <button
            id="btn-view-live-map"
            type="button"
            className="secondary-link-btn"
            onClick={handleViewLiveMapClick}
            disabled={isOpeningMap}
            title="Open live Google Maps driving navigation"
          >
            <Map size={13} />
            <span>View Live Map</span>
          </button>

          <button
            type="button"
            className={`secondary-link-btn ${isSimulating ? 'text-blue-600 font-bold' : ''}`}
            onClick={onToggleSimulate}
          >
            {isSimulating ? (
              <>
                <RotateCcw size={13} className="animate-spin-slow" />
                <span>Simulating...</span>
              </>
            ) : (
              <>
                <Play size={13} />
                <span>Test Simulator</span>
              </>
            )}
          </button>
        </div>
      </div>

      {/* Expandable Live Route Map Modal */}
      {showLiveMap && (
        <div className="arraivo-map-overlay" onClick={() => setShowLiveMap(false)}>
          <div className="arraivo-map-modal" onClick={(e) => e.stopPropagation()}>
            <div className="map-modal-header">
              <div className="flex items-center gap-2">
                <MapPin size={16} className="text-blue-600" />
                <span className="font-bold text-sm text-slate-900">Live Route to {destName}</span>
              </div>
              <button
                type="button"
                className="map-modal-close-btn"
                onClick={() => setShowLiveMap(false)}
              >
                <X size={18} />
              </button>
            </div>
            <div className="map-modal-body" ref={mapContainerRef} />
            <div className="map-modal-footer">
              <span className="text-xs text-slate-600">
                {displayRemDist} km remaining • Alarm set for {alertDistanceKm} km
              </span>
            </div>
          </div>
        </div>
      )}

      {/* Confirm Stop Trip Modal */}
      {confirmStopOpen && (
        <div className="modal-overlay">
          <div className="modal-dialog-card">
            <h3 className="modal-title">End This Trip?</h3>
            <p className="modal-desc">
              Are you sure you want to stop tracking? The arrival alarm will not
              sound once the trip is stopped.
            </p>
            <div className="modal-actions">
              <button
                type="button"
                className="btn-secondary-plain"
                onClick={() => setConfirmStopOpen(false)}
              >
                Continue Tracking
              </button>
              <button
                type="button"
                className="btn-danger-confirm"
                onClick={() => {
                  setConfirmStopOpen(false);
                  onStopTrip();
                }}
              >
                Yes, End Trip
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Navigation Error / Graceful Fallback Modal */}
      {navErrorModal && (
        <div className="modal-overlay" onClick={() => setNavErrorModal(null)}>
          <div className="modal-dialog-card" onClick={(e) => e.stopPropagation()}>
            <h3 className="modal-title">{navErrorModal.title}</h3>
            <p className="modal-desc">{navErrorModal.message}</p>
            <div className="modal-actions">
              <button
                type="button"
                className="btn-secondary-plain"
                onClick={() => setNavErrorModal(null)}
              >
                Close
              </button>
              {navErrorModal.canFallback && navErrorModal.onAction && (
                <button
                  type="button"
                  className="btn-danger-confirm"
                  style={{ background: '#1E6BFF' }}
                  onClick={navErrorModal.onAction}
                >
                  {navErrorModal.actionLabel || 'View Destination'}
                </button>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
