/**
 * App.jsx — TravelAlarm / Arrivo
 * Complete End-to-End Implementation matching Reference UI
 * 
 * Features:
 * - 10 Screens: Splash & Onboarding, Home Dashboard, Select Destination,
 *   Trip Setup, Location Permission, Active Tracking, Alarm Alert,
 *   Trip Summary, Past Trips, Settings.
 * - Live GPS & Capacitor/Web Geolocation with Haversine & OSRM road routing.
 * - Threshold-crossing distance alarm engine with duplicate-trigger suppression.
 * - Web Audio API synthesized siren chimes + mobile vibration loops.
 * - Screen Wake Lock to prevent phone display sleep.
 * - Full offline-first trip persistence + FastAPI backend sync.
 */

import React, { useState, useEffect, useRef, useCallback } from 'react';
import StatusBar from './components/StatusBar';
import BottomNavBar from './components/BottomNavBar';
import SplashScreen from './screens/SplashScreen';
import HomeScreen from './screens/HomeScreen';
import SelectDestinationScreen from './screens/SelectDestinationScreen';
import LocationPermissionScreen from './screens/LocationPermissionScreen';
import ActiveTripScreen from './screens/ActiveTripScreen';
import AlarmAlertScreen from './screens/AlarmAlertScreen';
import TripSummaryScreen from './screens/TripSummaryScreen';
import PastTripsScreen from './screens/PastTripsScreen';
import SettingsScreen from './screens/SettingsScreen';
import UsernameWelcomeScreen from './screens/UsernameWelcomeScreen';
import { getSavedUsername, saveUsername, clearSavedUsername } from './utils/userStorage';

import { Capacitor, registerPlugin } from '@capacitor/core';
import { useLocationPermission } from './hooks/useLocationPermission';

const LocationEnabler = registerPlugin('LocationEnabler');
import {
  BACKEND_URL,
  calculateDistance,
  haversineDistanceKm,
  fetchTrips,
  saveTrip,
  deleteTrip,
  stopActiveTripBackend,
  checkBackendHealth,
  cacheRouteBeforeTravel,
  saveTripRouteToCache,
  getCachedTripRoute,
} from './utils/api';
import { alarmAudio } from './utils/audioAlarm';

export default function App() {
  // ── Navigation State ─────────────────────────────────────────────────────
  // 'splash' | 'welcome' | 'home' | 'destination' | 'permission' | 'active_trip' | 'alarm' | 'summary' | 'trips' | 'settings'
  const [currentScreen, setCurrentScreen] = useState('splash');
  const [activeTab, setActiveTab] = useState('home');

  // ── User Profile ─────────────────────────────────────────────────────────
  const [userName, setUserName] = useState(() => getSavedUsername() || '');

  // ── Development Reset & Initialization ───────────────────────────────────
  useEffect(() => {
    // Expose resetArraivoUser for developer console testing
    window.resetArraivoUser = () => {
      clearSavedUsername();
      setUserName('');
      setCurrentScreen('welcome');
      console.log('Arraivo: Username cleared. Navigated to welcome screen.');
    };

    const params = new URLSearchParams(window.location.search);
    if (params.get('reset') === 'user' || params.get('reset') === 'username') {
      clearSavedUsername();
      setUserName('');
      setCurrentScreen('welcome');
    }
  }, []);

  // ── Welcome Navigation Handler ──────────────────────────────────────────
  const handleWelcomeComplete = useCallback((savedName) => {
    setUserName(savedName);
    setCurrentScreen('home');
    setActiveTab('home');
  }, []);

  // ── Destination & Trip Parameters ────────────────────────────────────────
  const [destination, setDestination] = useState({
    name: 'Parikkal',
    city: 'Ulundurpettai, Kallakurichi, Tamil Nadu',
    lat: 11.785145,
    lng: 79.367063,
  });
  const [alertDistanceKm, setAlertDistanceKm] = useState(3.0);

  // ── Appearance / Theme State ─────────────────────────────────────────────
  const [theme, setTheme] = useState(
    () => localStorage.getItem('arraivo_theme') || 'light'
  );

  const toggleTheme = () => {
    setTheme((prev) => (prev === 'dark' ? 'light' : 'dark'));
  };

  useEffect(() => {
    localStorage.setItem('arraivo_theme', theme);
    document.documentElement.setAttribute('data-theme', theme);
    document.body.setAttribute('data-theme', theme);
    if (theme === 'dark') {
      document.body.classList.add('theme-dark');
      document.body.classList.remove('theme-light');
    } else {
      document.body.classList.add('theme-light');
      document.body.classList.remove('theme-dark');
    }
  }, [theme]);

  // ── Active Trip State ────────────────────────────────────────────────────
  const [isTripActive, setIsTripActive] = useState(false);
  const [tripStartTime, setTripStartTime] = useState(null);
  const [initialDistanceKm, setInitialDistanceKm] = useState(5.0);
  const [remainingDistanceKm, setRemainingDistanceKm] = useState(null);
  const [travelledDistanceKm, setTravelledDistanceKm] = useState(0.0);
  const [routeDetails, setRouteDetails] = useState({
    routeType: 'pending',
    durationText: 'Calculating...',
    durationMin: null,
    straightLineKm: null,
  });

  // ── Alarm State ──────────────────────────────────────────────────────────
  const [isAlarmActive, setIsAlarmActive] = useState(false);
  const alarmFiredRef = useRef(false);
  const snoozeUntilRef = useRef(0);

  const isCurrentlySnoozed = useCallback(() => {
    if (snoozeUntilRef.current > 0 && Date.now() < snoozeUntilRef.current) {
      return true;
    }
    try {
      const saved = Number(localStorage.getItem('arraivo_snooze_until'));
      if (saved > Date.now()) {
        snoozeUntilRef.current = saved;
        return true;
      }
    } catch (_) {}
    return false;
  }, []);

  // ── Past Trips ───────────────────────────────────────────────────────────
  const [pastTrips, setPastTrips] = useState([]);

  // ── Simulator (for desktop/demonstration testing) ─────────────────────────
  const [isSimulating, setIsSimulating] = useState(false);
  const simOffsetRef = useRef(0.04);
  const simTimerRef = useRef(null);
  const tripStartCoordsRef = useRef(null);
  const lastEvalCoordsRef = useRef(null);
  const accumulatedWebTravelledRef = useRef(0.0);
  const isStartingTripRef = useRef(false);
  const distanceRequestSeqRef = useRef(0);

  // ── Screen Wake Lock ─────────────────────────────────────────────────────
  const wakeLockRef = useRef(null);
  const [gpsError, setGpsError] = useState(null);
  const [isBackendOnline, setIsBackendOnline] = useState(false);

  // ── Geolocation Hook ─────────────────────────────────────────────────────
  const {
    locationPermStatus,
    currentLocation,
    lastUpdated,
    locationError,
    hasValidLocation,
    isServicesOff,
    isPermanentlyDenied,
    isFetchingLocation,
    isNative,
    checkPermissionStatus,
    requestPermission,
    getCurrentLocation,
    openLocationSettings,
    startWatch,
    stopWatch,
    updateTrackingNotification,
  } = useLocationPermission();

  // ── Auto Background Offline Road Graph Download (First Launch) ───────────
  useEffect(() => {
    if (isNative && LocationEnabler && typeof LocationEnabler.getGraphStatus === 'function') {
      (async () => {
        try {
          const status = await LocationEnabler.getGraphStatus();
          if (!status || !status.isReady) {
            console.log('[Arraivo] Initializing offline India road graph download in background...');
            LocationEnabler.downloadGraph({
              backendUrl: BACKEND_URL,
              ...(currentLocation?.lat && currentLocation?.lng
                ? { currentLat: currentLocation.lat, currentLng: currentLocation.lng }
                : {}),
            }).catch((e) => {
              console.warn('[Arraivo] Background graph download notice:', e);
            });
          }
        } catch (err) {
          console.warn('[Arraivo] Graph status check notice:', err);
        }
      })();
    }
  }, [isNative]);

  // ── Load past trips on startup ───────────────────────────────────────────
  useEffect(() => {
    const loadTrips = async () => {
      const trips = await fetchTrips();
      setPastTrips(trips);
    };
    loadTrips();

    // Check backend health
    checkBackendHealth().then(setIsBackendOnline);

    // Initialize alarm audio tone and load custom song from IndexedDB if saved
    const savedTone = localStorage.getItem('arrivo_setting_tone') || 'transit';
    alarmAudio.setTone(savedTone);
    alarmAudio.loadCustomAudio();

    // Restore persistent snooze state if active
    try {
      const savedSnooze = Number(localStorage.getItem('arraivo_snooze_until'));
      if (savedSnooze > Date.now()) {
        snoozeUntilRef.current = savedSnooze;
        console.log('[App] Restored active snooze until:', new Date(savedSnooze).toLocaleTimeString());
      } else {
        localStorage.removeItem('arraivo_snooze_until');
      }
    } catch (_) {}
  }, []);

  // ── Screen Wake Lock Management ──────────────────────────────────────────
  useEffect(() => {
    const acquireLock = async () => {
      if (isTripActive && 'wakeLock' in navigator) {
        try {
          wakeLockRef.current = await navigator.wakeLock.request('screen');
        } catch (err) {
          console.warn('Wake Lock request notice:', err);
        }
      }
    };

    if (isTripActive) {
      acquireLock();
    } else {
      if (wakeLockRef.current) {
        wakeLockRef.current.release().catch(() => {});
        wakeLockRef.current = null;
      }
    }

    return () => {
      if (wakeLockRef.current) {
        wakeLockRef.current.release().catch(() => {});
        wakeLockRef.current = null;
      }
    };
  }, [isTripActive]);

  // ── Native Background Trip Restoration & Resume Synchronization ─────────
  const restoreActiveTripIfRunning = useCallback(async () => {
    if (isNative && LocationEnabler && typeof LocationEnabler.getLatestTripStatus === 'function') {
      try {
        const status = await LocationEnabler.getLatestTripStatus();
        if (status && status.isRunning && status.destLat && status.destLng) {
          console.log('[App] Restoring active trip from native background service:', status);
          const restoredDest = {
            name: status.destName || 'Destination',
            city: 'Active Trip',
            lat: Number(status.destLat),
            lng: Number(status.destLng),
          };
          setDestination(restoredDest);
          const alertDist = Number(status.alertDistanceKm) || 3.0;
          setAlertDistanceKm(alertDist);
          if (status.remainingDistanceKm != null && status.remainingDistanceKm >= 0) {
            setRemainingDistanceKm(Number(status.remainingDistanceKm));
          }
          if (status.travelledDistanceKm != null) {
            setTravelledDistanceKm(Number(status.travelledDistanceKm));
          }
          if (status.initialDistanceKm && status.initialDistanceKm > 0) {
            setInitialDistanceKm(Number(status.initialDistanceKm));
          }
          if (status.durationText || status.durationMin) {
            setRouteDetails({
              routeType: status.routeType || 'road',
              durationText: status.durationText || `${Math.round(status.durationMin)} min`,
              durationMin: status.durationMin || Math.round((status.remainingDistanceKm || 1) * 2.2),
              straightLineKm: null,
            });
          }
          setIsTripActive(true);
          setActiveTab('map');

          if (status.isSnoozed && status.snoozeUntil > Date.now()) {
            snoozeUntilRef.current = status.snoozeUntil;
            try {
              localStorage.setItem('arraivo_snooze_until', String(status.snoozeUntil));
            } catch (_) {}
          }
          const currentlySnoozed = isCurrentlySnoozed() || (status.isSnoozed && status.snoozeUntil > Date.now());

          if (status.alarmFired && !currentlySnoozed) {
            alarmFiredRef.current = true;
            setIsAlarmActive(true);
            alarmAudio.startAlarm();
            setCurrentScreen('alarm');
          } else {
            if (currentlySnoozed) {
              alarmFiredRef.current = false;
              setIsAlarmActive(false);
              alarmAudio.stopAlarm();
            }
            setCurrentScreen('active_trip');
          }

          // Re-attach live 5-second GPS updates
          startWatch(
            (update) => {
              setGpsError(null);
              if (update && update.remainingDistanceKm != null && update.travelledDistanceKm != null && update.remainingDistanceKm >= 0) {
                setRemainingDistanceKm(update.remainingDistanceKm);
                setTravelledDistanceKm(update.travelledDistanceKm);
                if (update.initialDistanceKm && update.initialDistanceKm > 0) {
                  setInitialDistanceKm((prev) => Math.max(prev || 0, update.initialDistanceKm));
                }
                if (update.durationText || update.durationMin) {
                  setRouteDetails({
                    routeType: update.routeType || 'road',
                    durationText: update.durationText || `${Math.round(update.durationMin)} min`,
                    durationMin: update.durationMin || Math.round(update.remainingDistanceKm * 2.2),
                    straightLineKm: update.straightLineKm || null,
                  });
                }
                const isSnoozedNow = isCurrentlySnoozed() || (update.isSnoozed && update.snoozeUntil > Date.now());
                if (update.alarmFired && !alarmFiredRef.current && !isSnoozedNow) {
                  alarmFiredRef.current = true;
                  setIsAlarmActive(true);
                  alarmAudio.startAlarm();
                  setCurrentScreen('alarm');
                }
              } else if (update && (update.routeType === 'unavailable' || (update.remainingDistanceKm != null && update.remainingDistanceKm < 0))) {
                setRemainingDistanceKm(null);
                if (update.travelledDistanceKm != null) {
                  setTravelledDistanceKm(update.travelledDistanceKm);
                }
                setRouteDetails((prev) => ({
                  ...(prev || {}),
                  routeType: 'unavailable',
                  durationText: 'Unavailable',
                  durationMin: null,
                }));
              } else if (update && update.lat && update.lng) {
                evaluateDistance(update.lat, update.lng, restoredDest, alertDist);
              }
            },
            (msg) => setGpsError(msg),
            {
              destLat: status.destLat,
              destLng: status.destLng,
              destName: status.destName || 'Destination',
              alertDistance: alertDist,
              backendUrl: BACKEND_URL,
            }
          );
          return true;
        } else {
          // If native background service is not running, clear temporary active trip/alarm state
          setIsTripActive(false);
          setIsAlarmActive(false);
          alarmFiredRef.current = false;
          snoozeUntilRef.current = 0;
          try {
            localStorage.removeItem('arraivo_snooze_until');
          } catch (_) {}
          alarmAudio.stopAlarm();
        }
      } catch (err) {
        console.warn('[App] Error in restoreActiveTripIfRunning:', err);
      }
    }
    return false;
  }, [isNative, startWatch, isCurrentlySnoozed]);

  // ── Splash Screen Finish Handler ──────────────────────────────────────────
  const handleSplashFinish = useCallback(async () => {
    const didRestore = await restoreActiveTripIfRunning();
    if (didRestore) return;

    // Active trip was not running: clean up any lingering active alarm/snooze runtime state
    try {
      localStorage.removeItem('arraivo_snooze_until');
    } catch (_) {}
    snoozeUntilRef.current = 0;
    alarmFiredRef.current = false;
    setIsAlarmActive(false);
    setIsTripActive(false);
    alarmAudio.stopAlarm();

    const saved = getSavedUsername();
    if (saved) {
      setUserName(saved);
      setCurrentScreen('home');
    } else {
      setCurrentScreen('welcome');
    }
  }, [restoreActiveTripIfRunning]);

  useEffect(() => {
    const handleResumeSync = async () => {
      if (isNative && LocationEnabler && typeof LocationEnabler.getLatestTripStatus === 'function') {
        try {
          const status = await LocationEnabler.getLatestTripStatus();
          if (status && status.isRunning) {
            if (!isTripActive) {
              await restoreActiveTripIfRunning();
              return;
            }
            if (status.remainingDistanceKm != null && status.remainingDistanceKm >= 0) {
              setRemainingDistanceKm(status.remainingDistanceKm);
              if (status.travelledDistanceKm != null) {
                setTravelledDistanceKm(status.travelledDistanceKm);
              }
              if (status.initialDistanceKm && status.initialDistanceKm > 0) {
                setInitialDistanceKm((prev) => Math.max(prev || 0, status.initialDistanceKm));
              }
              if (status.durationText || status.durationMin) {
                setRouteDetails({
                  routeType: status.routeType || 'road',
                  durationText: status.durationText || `${Math.round(status.durationMin)} min`,
                  durationMin: status.durationMin || Math.round(status.remainingDistanceKm * 2.2),
                  straightLineKm: status.straightLineKm || null,
                });
              }
              if (status.isSnoozed && status.snoozeUntil > Date.now()) {
                snoozeUntilRef.current = status.snoozeUntil;
                try {
                  localStorage.setItem('arraivo_snooze_until', String(status.snoozeUntil));
                } catch (_) {}
              }
              const isSnoozedNow = isCurrentlySnoozed() || (status.isSnoozed && status.snoozeUntil > Date.now());
              if (status.alarmFired && !alarmFiredRef.current && !isSnoozedNow) {
                alarmFiredRef.current = true;
                setIsAlarmActive(true);
                alarmAudio.startAlarm();
                setCurrentScreen('alarm');
              }
            } else if (status.routeType === 'unavailable' || (status.remainingDistanceKm != null && status.remainingDistanceKm < 0)) {
              setRemainingDistanceKm(null);
              if (status.travelledDistanceKm != null) {
                setTravelledDistanceKm(status.travelledDistanceKm);
              }
              setRouteDetails((prev) => ({
                ...(prev || {}),
                routeType: 'unavailable',
                durationText: 'Unavailable',
                durationMin: null,
              }));
            }
          }
        } catch (_) {}
      }
    };

    document.addEventListener('visibilitychange', handleResumeSync);
    window.addEventListener('focus', handleResumeSync);
    return () => {
      document.removeEventListener('visibilitychange', handleResumeSync);
      window.removeEventListener('focus', handleResumeSync);
    };
  }, [isTripActive, isNative, restoreActiveTripIfRunning, isCurrentlySnoozed]);

  // ── Core Distance Evaluation & Real Distance Alarm Engine ────────────────
  const evaluateDistance = useCallback(
    async (lat, lng, dest, thresholdKm) => {
      if (lat == null || lng == null || !dest?.lat || !dest?.lng) return;
      const curLat = Number(lat);
      const curLng = Number(lng);
      const dLat = Number(dest.lat);
      const dLng = Number(dest.lng);
      const thresh = Number(thresholdKm);

      if (
        !Number.isFinite(curLat) ||
        !Number.isFinite(curLng) ||
        !Number.isFinite(dLat) ||
        !Number.isFinite(dLng)
      ) {
        return;
      }

      const requestSeq = ++distanceRequestSeqRef.current;

      try {
        setGpsError(null);

        // Record trip starting location on first valid GPS fix if not already set
        if (!tripStartCoordsRef.current) {
          tripStartCoordsRef.current = { lat: curLat, lng: curLng };
        }

        // 1. Instant local Haversine distance
        const straightDist = haversineDistanceKm(curLat, curLng, dLat, dLng);

        // Accumulate consecutive movement distance for web / non-native fallback
        const prevCoords = lastEvalCoordsRef.current;
        if (prevCoords) {
          const stepDelta = haversineDistanceKm(prevCoords.lat, prevCoords.lng, curLat, curLng);
          if (stepDelta >= 0.008 && stepDelta <= 0.35) {
            accumulatedWebTravelledRef.current = Number((accumulatedWebTravelledRef.current + stepDelta).toFixed(2));
          }
        }
        lastEvalCoordsRef.current = { lat: curLat, lng: curLng };

        const localTravelled = accumulatedWebTravelledRef.current > 0
          ? accumulatedWebTravelledRef.current
          : (tripStartCoordsRef.current
            ? haversineDistanceKm(tripStartCoordsRef.current.lat, tripStartCoordsRef.current.lng, curLat, curLng)
            : 0.0);

        setTravelledDistanceKm((prev) => (prev === 0 ? localTravelled : prev));

        // 2. Road Routing / Backend calculation
        const result = await calculateDistance({
          currentLat: curLat,
          currentLng: curLng,
          destLat: dLat,
          destLng: dLng,
          alertDistance: thresh,
          startLat: tripStartCoordsRef.current?.lat,
          startLng: tripStartCoordsRef.current?.lng,
          previousLat: prevCoords?.lat,
          previousLng: prevCoords?.lng,
          accumulatedTravelledKm: localTravelled,
        });

        // STALE RESPONSE PROTECTION: Discard if a newer GPS fix was evaluated while in-flight
        if (requestSeq !== distanceRequestSeqRef.current) {
          return;
        }

        const isRoadVerified = (result.route_type === 'road' || result.route_type === 'cached_road')
          && result.is_valid !== false
          && result.distance_km != null
          && Number.isFinite(Number(result.distance_km));
        const dist = isRoadVerified ? Math.max(0, Number(result.distance_km)) : null;
        const travelled = Math.max(0, Number(result.travelled_distance_km ?? localTravelled));

        setRemainingDistanceKm(dist);
        setTravelledDistanceKm(travelled);

        // Keep initial journey distance accurate (never inject unverified Haversine as road distance)
        if (dist != null) {
          setInitialDistanceKm((prevInit) => {
            if (!prevInit || prevInit < dist) {
              return dist;
            }
            return prevInit;
          });
        }

        setRouteDetails({
          routeType: result.route_type || (dist != null ? 'road' : 'unavailable'),
          routeSource: result.route_source || result.calculation_source || 'unavailable',
          durationText: dist != null
            ? (result.duration_text || (result.duration_min ? `${Math.round(result.duration_min)} min` : ''))
            : 'Unavailable',
          durationMin: dist != null ? (result.duration_min || Math.round(dist * 2.2)) : null,
          straightLineKm: result.straight_line_km || straightDist,
        });

        // Update persistent Android notification if native
        if (updateTrackingNotification) {
          updateTrackingNotification(
            `Arrivo: ${dest.name || 'Trip Active'}`,
            dist != null
              ? `${dist < 10 ? dist.toFixed(1) : Math.round(dist)} km remaining • Alarm at ${thresh} km`
              : `Searching verified road route • Alarm at ${thresh} km`
          );
        }

        // 3. Threshold Crossing Detection:
        // STRICT REQUIREMENT: Only verified road route distance can satisfy the alarm threshold.
        // Unavailable / unverified distances must NEVER trigger an alarm!
        const isWithinThreshold = isRoadVerified && dist != null && dist <= thresh;
        const isSnoozed = isCurrentlySnoozed();

        if (isWithinThreshold && !isSnoozed && !alarmFiredRef.current) {
          // On native Android, TripTrackingService is the authoritative background alarm engine
          // (which fires even when screen is OFF/locked). On web/browser, trigger here directly.
          if (!isNative) {
            alarmFiredRef.current = true;
            setIsAlarmActive(true);
            alarmAudio.startAlarm();
            setCurrentScreen('alarm');
          }
        }
      } catch (err) {
        console.warn('Distance evaluation notice:', err);
      }
    },
    [updateTrackingNotification, isNative, isCurrentlySnoozed]
  );

  // ── Foreground Snooze Expiration Monitor ─────────────────────────────────
  useEffect(() => {
    if (!isTripActive) return;
    const interval = setInterval(() => {
      if (snoozeUntilRef.current > 0 && Date.now() >= snoozeUntilRef.current) {
        console.log('[App] Foreground snooze elapsed.');
        snoozeUntilRef.current = 0;
        try {
          localStorage.removeItem('arraivo_snooze_until');
        } catch (_) {}
        // On web fallback, trigger proximity check if within threshold
        if (!isNative && currentLocation?.lat && currentLocation?.lng && destination) {
          evaluateDistance(currentLocation.lat, currentLocation.lng, destination, alertDistanceKm);
        }
      }
    }, 1000);
    return () => clearInterval(interval);
  }, [isTripActive, isNative, currentLocation, destination, alertDistanceKm, evaluateDistance]);

  // ── Start Trip Action ────────────────────────────────────────────────────
  const handleStartTrip = async (dest, distKm) => {
    if (isStartingTripRef.current) return;
    isStartingTripRef.current = true;

    // Pre-warm Web Audio Context on user gesture to avoid browser autoplay restrictions
    try {
      alarmAudio.initContext();
    } catch (_) {}

    setDestination(dest);
    const parsedDist = Math.max(0.1, Number(distKm) || 3.0);
    setAlertDistanceKm(parsedDist);

    // Check location permission
    let perm = locationPermStatus;
    if (perm === 'idle' || perm === 'checking') {
      perm = await checkPermissionStatus();
    }

    if (perm !== 'granted') {
      isStartingTripRef.current = false;
      setCurrentScreen('permission');
      return;
    }

    // Permission is granted: proceed to launch active trip with real location
    await initiateActiveTracking(dest, parsedDist, currentLocation);
    isStartingTripRef.current = false;
  };

  const initiateActiveTracking = async (dest, distKm, initialLoc = null) => {
    alarmFiredRef.current = false;
    snoozeUntilRef.current = 0;
    try {
      localStorage.removeItem('arraivo_snooze_until');
    } catch (_) {}
    setIsTripActive(true);
    setTripStartTime(new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }));

    // Real location resolution: never invent coordinates or use mock locations
    const loc = initialLoc || currentLocation;
    if (loc?.lat && loc?.lng) {
      tripStartCoordsRef.current = { lat: loc.lat, lng: loc.lng };
      const instantKm = haversineDistanceKm(loc.lat, loc.lng, dest.lat, dest.lng);
      setRemainingDistanceKm(null);
      setInitialDistanceKm(null);
      setRouteDetails({
        routeType: 'pending',
        durationText: 'Calculating...',
        durationMin: null,
        straightLineKm: instantKm,
      });
      setTravelledDistanceKm(0.0);
      evaluateDistance(loc.lat, loc.lng, dest, distKm).catch(() => {});

      // Ensure selective regional graph packs covering origin/destination are available offline
      if (isNative && LocationEnabler && typeof LocationEnabler.downloadGraph === 'function') {
        LocationEnabler.downloadGraph({
          backendUrl: BACKEND_URL,
          currentLat: loc.lat,
          currentLng: loc.lng,
          destLat: dest.lat,
          destLng: dest.lng,
        }).catch(() => {});
      }

      // Pre-cache highway route for offline capability
      cacheRouteBeforeTravel({
        startLat: loc.lat,
        startLng: loc.lng,
        destLat: dest.lat,
        destLng: dest.lng,
        destName: dest.name,
        alertDistance: distKm,
      }).then((cached) => {
        if (cached && isNative && LocationEnabler && typeof LocationEnabler.cacheTripRoute === 'function') {
          LocationEnabler.cacheTripRoute({
            destLat: dest.lat,
            destLng: dest.lng,
            cachedRouteJson: JSON.stringify(cached),
          }).catch(() => {});
        }
      }).catch(() => {});
    } else {
      tripStartCoordsRef.current = null;
      setRemainingDistanceKm(null);
      setTravelledDistanceKm(0.0);
    }

    // Transition to Active Trip screen IMMEDIATELY
    setCurrentScreen('active_trip');
    setActiveTab('map');

    // If exact location wasn't available yet, request high-accuracy position immediately!
    if (!loc) {
      getCurrentLocation({ force: true })
        .then((freshLoc) => {
          if (freshLoc?.lat && freshLoc?.lng) {
            setGpsError(null);
            evaluateDistance(freshLoc.lat, freshLoc.lng, dest, distKm);
          }
        })
        .catch((err) => {
          setGpsError(err?.message || 'Searching for GPS signal...');
        });
    }

    // Start continuous live GPS watch + 5-second interval engine with native trip configuration
    startWatch(
      (update) => {
        setGpsError(null);
        if (update && update.remainingDistanceKm != null && update.travelledDistanceKm != null && update.remainingDistanceKm >= 0) {
          setRemainingDistanceKm(update.remainingDistanceKm);
          setTravelledDistanceKm(update.travelledDistanceKm);
          if (update.initialDistanceKm && update.initialDistanceKm > 0) {
            setInitialDistanceKm((prev) => Math.max(prev || 0, update.initialDistanceKm));
          }
          if (update.durationText || update.durationMin) {
            setRouteDetails({
              routeType: update.routeType || 'road',
              durationText: update.durationText || `${Math.round(update.durationMin)} min`,
              durationMin: update.durationMin || Math.round(update.remainingDistanceKm * 2.2),
              straightLineKm: update.straightLineKm || null,
            });
          }
          const isSnoozedNow = isCurrentlySnoozed() || (update.isSnoozed && update.snoozeUntil > Date.now());
          if (update.alarmFired && !alarmFiredRef.current && !isSnoozedNow) {
            alarmFiredRef.current = true;
            setIsAlarmActive(true);
            alarmAudio.startAlarm();
            setCurrentScreen('alarm');
          }
        } else if (update && (update.routeType === 'unavailable' || (update.remainingDistanceKm != null && update.remainingDistanceKm < 0))) {
          setRemainingDistanceKm(null);
          if (update.travelledDistanceKm != null) {
            setTravelledDistanceKm(update.travelledDistanceKm);
          }
          setRouteDetails((prev) => ({
            ...(prev || {}),
            routeType: 'unavailable',
            durationText: 'Unavailable',
            durationMin: null,
          }));
        } else if (update?.lat && update?.lng) {
          evaluateDistance(update.lat, update.lng, dest, distKm);
        }
      },
      (msg) => {
        setGpsError(msg);
      },
      {
        destLat: dest?.lat,
        destLng: dest?.lng,
        destName: dest?.name || 'Destination',
        alertDistance: distKm,
        startLat: tripStartCoordsRef.current?.lat,
        startLng: tripStartCoordsRef.current?.lng,
        backendUrl: BACKEND_URL,
        alarmTone: localStorage.getItem('arrivo_setting_tone') || 'transit',
        cachedRouteJson: localStorage.getItem('arraivo_active_trip_route_cache_v1') || undefined,
      }
    );
  };

  // ── Location Permission Screen Actions ───────────────────────────────────
  const handleAllowLocation = async () => {
    try {
      alarmAudio.initContext();
    } catch (_) {}

    try {
      const loc = await requestPermission();
      if (loc?.lat && loc?.lng) {
        await initiateActiveTracking(destination, alertDistanceKm, loc);
      }
    } catch (err) {
      console.warn('Location request fallback:', err);
    }
  };

  const handleNotNowLocation = () => {
    // User chose not to grant permission: safely return to destination selection
    setCurrentScreen('destination');
    setActiveTab('map');
  };

  // ── Alarm Screen Actions ─────────────────────────────────────────────────
  const handleSnooze = () => {
    alarmAudio.stopAlarm();
    setIsAlarmActive(false);

    // Snooze for 5 minutes (or configured snooze)
    const snoozeMins = Number(localStorage.getItem('arrivo_setting_snooze')) || 5;
    const expireTime = Date.now() + snoozeMins * 60 * 1000;
    snoozeUntilRef.current = expireTime;
    try {
      localStorage.setItem('arraivo_snooze_until', String(expireTime));
    } catch (_) {}

    alarmFiredRef.current = false;

    // Call native snooze method to schedule exact AlarmManager wake-up and silence native background alarm
    if (isNative && LocationEnabler && typeof LocationEnabler.snoozeAlarm === 'function') {
      LocationEnabler.snoozeAlarm({ minutes: snoozeMins }).catch((err) => {
        console.warn('[App] Native snoozeAlarm error:', err);
      });
    } else if (isNative && LocationEnabler && typeof LocationEnabler.stopAlarm === 'function') {
      LocationEnabler.stopAlarm().catch(() => {});
    }

    setCurrentScreen('active_trip');
  };

  const handleStopAlarm = () => {
    alarmAudio.stopAlarm();
    if (isNative && LocationEnabler && typeof LocationEnabler.stopAlarm === 'function') {
      LocationEnabler.stopAlarm().catch(() => {});
    }
    setIsAlarmActive(false);
    snoozeUntilRef.current = 0;
    try {
      localStorage.removeItem('arraivo_snooze_until');
    } catch (_) {}
    // Alarm fired state remains true so it does NOT trigger again during this trip!
    // Move to Trip Summary ("Trip Ongoing")
    setCurrentScreen('summary');
  };

  // ── Stop / End Trip & Save to History ────────────────────────────────────
  const handleStopTrip = async () => {
    stopWatch();
    stopActiveTripBackend('active-trip').catch(() => {});
    alarmAudio.stopAlarm();
    setIsTripActive(false);
    setIsAlarmActive(false);
    setIsSimulating(false);
    if (simTimerRef.current) clearInterval(simTimerRef.current);
    snoozeUntilRef.current = 0;
    try {
      localStorage.removeItem('arraivo_snooze_until');
    } catch (_) {}
    const startCoords = tripStartCoordsRef.current;
    tripStartCoordsRef.current = null;
    lastEvalCoordsRef.current = null;
    accumulatedWebTravelledRef.current = 0.0;
    isStartingTripRef.current = false;
    setRemainingDistanceKm(null);
    setTravelledDistanceKm(0.0);
    setGpsError(null);

    // Save trip to history
    const completedTrip = {
      id: `trip-${Date.now()}`,
      destination_name: destination.name,
      destination_city: destination.city || 'Tamil Nadu',
      destination_latitude: destination.lat,
      destination_longitude: destination.lng,
      start_latitude: startCoords?.lat,
      start_longitude: startCoords?.lng,
      alert_distance_km: alertDistanceKm,
      distance_at_start_km: initialDistanceKm || 5.0,
      status: 'completed',
      start_time: tripStartTime || new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
      end_time: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
      duration_text: routeDetails?.durationText || '~ 20 min',
      alarm_triggered: alarmFiredRef.current,
      created_at: `Today, ${new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`,
    };

    await saveTrip(completedTrip);
    const updated = await fetchTrips();
    setPastTrips(updated);

    setCurrentScreen('home');
    setActiveTab('home');
  };

  const handleSetAnotherDestination = () => {
    stopWatch();
    alarmAudio.stopAlarm();
    setIsTripActive(false);
    setIsAlarmActive(false);
    snoozeUntilRef.current = 0;
    try {
      localStorage.removeItem('arraivo_snooze_until');
    } catch (_) {}
    tripStartCoordsRef.current = null;
    isStartingTripRef.current = false;
    setRemainingDistanceKm(null);
    setTravelledDistanceKm(0.0);
    setGpsError(null);
    setCurrentScreen('destination');
    setActiveTab('map');
  };

  // ── Simulator Mode (Desktop Demo) ────────────────────────────────────────
  const handleToggleSimulate = () => {
    if (isSimulating) {
      setIsSimulating(false);
      if (simTimerRef.current) clearInterval(simTimerRef.current);
    } else {
      setIsSimulating(true);
      simOffsetRef.current = 0.035;

      simTimerRef.current = setInterval(() => {
        simOffsetRef.current = Math.max(0.002, simOffsetRef.current - 0.006);
        const simLat = destination.lat + simOffsetRef.current;
        const simLng = destination.lng + simOffsetRef.current;
        evaluateDistance(simLat, simLng, destination, alertDistanceKm);

        if (simOffsetRef.current <= 0.005) {
          clearInterval(simTimerRef.current);
          setIsSimulating(false);
        }
      }, 1500);
    }
  };

  // ── Tab Navigation ───────────────────────────────────────────────────────
  const handleTabChange = (tabId) => {
    setActiveTab(tabId);
    if (tabId === 'home') {
      setCurrentScreen('home');
    } else if (tabId === 'trips') {
      setCurrentScreen('trips');
    } else if (tabId === 'map') {
      if (isTripActive) {
        setCurrentScreen('active_trip');
      } else {
        setCurrentScreen('destination');
      }
    } else if (tabId === 'settings') {
      setCurrentScreen('settings');
    }
  };

  // ── Delete Past Trip ─────────────────────────────────────────────────────
  const handleDeleteTrip = async (id) => {
    await deleteTrip(id);
    const updated = await fetchTrips();
    setPastTrips(updated);
  };

  // ── Select Past Trip to re-run ───────────────────────────────────────────
  const handleSelectRecentTrip = (trip) => {
    if (!currentLocation) {
      getCurrentLocation().catch(() => {});
    }
    setDestination({
      name: trip.destination_name,
      city: trip.destination_city || 'Tamil Nadu',
      lat: trip.destination_latitude || 11.0168,
      lng: trip.destination_longitude || 76.9558,
    });
    setAlertDistanceKm(trip.alert_distance_km || 3.0);
    setCurrentScreen('destination');
    setActiveTab('map');
  };

  // ── Render Active Screen ─────────────────────────────────────────────────
  const renderScreen = () => {
    switch (currentScreen) {
      case 'splash':
        return <SplashScreen onFinish={handleSplashFinish} />;

      case 'welcome':
        return <UsernameWelcomeScreen onComplete={handleWelcomeComplete} />;

      case 'home':
        return (
          <HomeScreen
            userName={userName}
            recentTrips={pastTrips}
            theme={theme}
            onToggleTheme={toggleTheme}
            onSetDestination={() => {
              if (!currentLocation) {
                getCurrentLocation().catch(() => {});
              }
              setCurrentScreen('destination');
              setActiveTab('map');
            }}
            onSelectRecentTrip={handleSelectRecentTrip}
            onViewAllTrips={() => {
              setCurrentScreen('trips');
              setActiveTab('trips');
            }}
            onOpenSettings={() => {
              setCurrentScreen('settings');
              setActiveTab('settings');
            }}
            onTabChange={handleTabChange}
            isTripActive={isTripActive}
            activeDestination={destination}
            remainingDistance={remainingDistanceKm}
            onResumeTrip={() => setCurrentScreen('active_trip')}
          />
        );

      case 'destination':
        return (
          <SelectDestinationScreen
            initialDestination={destination}
            initialAlertDistanceKm={alertDistanceKm}
            currentLocation={currentLocation}
            isFetchingLocation={isFetchingLocation}
            locationPermStatus={locationPermStatus}
            onGetLocation={getCurrentLocation}
            onRequestPermission={requestPermission}
            onBack={() => setCurrentScreen('home')}
            onStartTrip={handleStartTrip}
            theme={theme}
            onToggleTheme={toggleTheme}
          />
        );

      case 'permission':
        return (
          <LocationPermissionScreen
            permissionStatus={locationPermStatus}
            errorMessage={locationError}
            isServicesOff={isServicesOff}
            isPermanentlyDenied={isPermanentlyDenied}
            onAllowLocation={handleAllowLocation}
            onNotNow={handleNotNowLocation}
            onOpenSettings={openLocationSettings}
            theme={theme}
          />
        );

      case 'active_trip':
        return (
          <ActiveTripScreen
            destination={destination}
            alertDistanceKm={alertDistanceKm}
            currentLocation={currentLocation}
            remainingDistanceKm={remainingDistanceKm}
            initialDistanceKm={initialDistanceKm}
            travelledDistanceKm={travelledDistanceKm}
            routeDetails={routeDetails}
            gpsError={gpsError}
            lastUpdatedTime={lastUpdated}
            isSimulating={isSimulating}
            onToggleSimulate={handleToggleSimulate}
            onStopTrip={handleStopTrip}
            onOpenSettings={() => {
              setCurrentScreen('settings');
              setActiveTab('settings');
            }}
            onSnooze={handleSnooze}
            theme={theme}
            onToggleTheme={toggleTheme}
            onGetLocation={getCurrentLocation}
          />
        );

      case 'alarm':
        return (
          <AlarmAlertScreen
            destination={destination}
            remainingDistanceKm={remainingDistanceKm}
            alertDistanceKm={alertDistanceKm}
            onSnooze={handleSnooze}
            onStopAlarm={handleStopAlarm}
            theme={theme}
          />
        );

      case 'summary':
        return (
          <TripSummaryScreen
            destination={destination}
            startDistanceKm={initialDistanceKm}
            alertDistanceKm={alertDistanceKm}
            durationText={routeDetails?.durationText}
            onEndTrip={handleStopTrip}
            onSetAnotherDestination={handleSetAnotherDestination}
            theme={theme}
          />
        );

      case 'trips':
        return (
          <PastTripsScreen
            trips={pastTrips}
            onBack={() => setCurrentScreen('home')}
            onSelectTrip={handleSelectRecentTrip}
            onDeleteTrip={handleDeleteTrip}
            onStartNewTrip={() => {
              setCurrentScreen('destination');
              setActiveTab('map');
            }}
            onTabChange={handleTabChange}
            isTripActive={isTripActive}
            showBottomNav={true}
            theme={theme}
            onToggleTheme={toggleTheme}
          />
        );

      case 'settings':
        return (
          <SettingsScreen
            userName={userName}
            onUpdateUserName={(newName) => {
              setUserName(newName);
              saveUsername(newName);
            }}
            locationPermStatus={locationPermStatus}
            onRequestPermission={requestPermission}
            onOpenLocationSettings={openLocationSettings}
            onTabChange={handleTabChange}
            isTripActive={isTripActive}
            showBottomNav={true}
            onBack={() => setCurrentScreen('home')}
            theme={theme}
            onToggleTheme={toggleTheme}
            onSetTheme={setTheme}
          />
        );

      default:
        return null;
    }
  };

  return (
    <div
      className={`travel-alarm-viewport-wrapper ${theme === 'dark' ? 'theme-dark' : 'theme-light'}`}
      data-theme={theme}
    >
      <div
        className={`travel-alarm-phone-frame ${theme === 'dark' ? 'theme-dark' : 'theme-light'}`}
        data-theme={theme}
      >
        {renderScreen()}
      </div>
    </div>
  );
}
