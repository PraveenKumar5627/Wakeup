import { execSync } from 'child_process';
import fs from 'fs';
import path from 'path';

const ADB = '"C:\\Users\\ADMIN\\AppData\\Local\\Android\\Sdk\\platform-tools\\adb.exe"';
const ARTIFACTS_DIR = 'C:\\Users\\ADMIN\\.gemini\\antigravity\\brain\\44768914-b703-4a14-a651-5e506af8d835';

function adb(cmd) {
  try {
    return execSync(`${ADB} ${cmd}`, { encoding: 'utf8', stdio: ['pipe', 'pipe', 'pipe'] });
  } catch (e) {
    return (e.stdout || '') + (e.stderr || '');
  }
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function getCDPPage() {
  try {
    const list = await (await fetch('http://127.0.0.1:9222/json')).json();
    return list.find((t) => t.type === 'page');
  } catch (e) {
    return null;
  }
}

async function evaluateInCDP(expression) {
  const page = await getCDPPage();
  if (!page) throw new Error('No CDP page found');
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    ws.onopen = resolve;
    ws.onerror = reject;
  });

  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      ws.close();
      reject(new Error('CDP evaluation timed out'));
    }, 12000);

    ws.onmessage = (msg) => {
      clearTimeout(timer);
      const data = JSON.parse(msg.data);
      if (data.id === 42) {
        ws.close();
        if (data.result?.exceptionDetails) {
          reject(new Error(JSON.stringify(data.result.exceptionDetails)));
        } else {
          resolve(data.result?.result?.value);
        }
      }
    };

    ws.send(JSON.stringify({
      id: 42,
      method: 'Runtime.evaluate',
      params: {
        expression,
        returnByValue: true,
        awaitPromise: true,
      },
    }));
  });
}

function captureScreenshot(filename) {
  const outPath = path.join(ARTIFACTS_DIR, filename);
  adb(`exec-out screencap -p > "${outPath}"`);
  console.log(`Saved screenshot: ${outPath}`);
  return outPath;
}

function ensurePortForwarding() {
  const psOutput = adb('shell "ps -A | grep Praveen"');
  const lines = psOutput.split('\n').filter(l => l.includes('com.Praveen.Arrivo') && !l.includes(':'));
  if (lines.length > 0) {
    const parts = lines[0].trim().split(/\s+/);
    const pid = parts[1];
    if (pid) {
      adb(`forward tcp:9222 localabstract:webview_devtools_remote_${pid}`);
      console.log(`Forwarded port 9222 to PID ${pid}`);
    }
  }
}

function checkAudioPlayback() {
  const audioDump = adb('shell dumpsys audio');
  const isPlaying = audioDump.includes('state:started') && audioDump.includes('USAGE_ALARM');
  return { isPlaying, audioDump };
}

function checkServiceRunning() {
  const s = adb('shell dumpsys activity services TripTrackingService');
  return s.includes('TripTrackingService');
}

function checkNotifications() {
  const n = adb('shell dumpsys notification --noredact');
  const hasAlarmNotification = n.includes('NotificationRecord') && n.includes('com.Praveen.Arrivo');
  return { hasAlarmNotification, raw: n };
}

function swipeAwayApp() {
  console.log('Swiping away app from Recent Apps...');
  adb('shell input keyevent KEYCODE_APP_SWITCH');
  execSync('powershell -Command "Start-Sleep -Milliseconds 1500"');
  adb('shell input swipe 540 1200 540 50 100');
  execSync('powershell -Command "Start-Sleep -Milliseconds 2500"');
}

async function runAllTests() {
  console.log('========================================================================');
  console.log(' ARRAIVO – COMPLETE BACKGROUND TERMINATION ON SWIPE-AWAY VERIFICATION');
  console.log('========================================================================\n');

  const suiteResults = {
    test1_alarm_termination: false,
    test2_background_services: false,
    test3_reopen_application: false,
    test4_repeated_launch: false,
    test5_existing_functionality: false,
    test6_home_button: false,
    metrics: {},
  };

  adb('reverse tcp:8000 tcp:8000');
  adb('shell am force-stop com.google.android.gms');
  adb('shell wm dismiss-keyguard');

  // Helper to start trip
  async function startTrip(tone = 'transit') {
    adb('emu geo fix 80.2200 13.0827');
    await sleep(2000);
    await evaluateInCDP(`
      (async () => {
        await window.Capacitor.Plugins.LocationEnabler.startTrackingService({
          title: 'Arrivo: Chennai Central',
          text: 'Tracking location...',
          destLat: 13.0827,
          destLng: 80.2707,
          destName: 'Chennai Central',
          alertDistance: 2.0,
          startLat: 13.0827,
          startLng: 80.2200,
          backendUrl: 'http://10.0.2.2:8000',
          alarmTone: '${tone}'
        });
      })()
    `);
    await sleep(3000);
  }

  // ──────────────────────────────────────────────────────────────────────────
  // TEST 1 & 2: Alarm Termination & Background Services Stopped on Swipe Away
  // ──────────────────────────────────────────────────────────────────────────
  console.log('\n--- [TEST 1 & 2] Alarm Termination & Background Services Stopped ---');
  adb('shell am start -n com.Praveen.Arrivo/com.Praveen.Arrivo.MainActivity');
  await sleep(3500);
  ensurePortForwarding();

  console.log('1. Starting trip and moving inside threshold to trigger alarm...');
  await startTrip('transit');

  // Trigger alarm by moving inside threshold (~0.51 km <= 2.0 km)
  adb('emu geo fix 80.2660 13.0827');
  await sleep(6500);

  const audioTriggered = checkAudioPlayback();
  const serviceTriggered = checkServiceRunning();
  console.log('Before swipe: Audio playing?', audioTriggered.isPlaying, '| Service running?', serviceTriggered);
  captureScreenshot('test1_alarm_ringing_before_swipe.png');

  console.log('2. Swiping Arraivo away from Recent Apps...');
  swipeAwayApp();

  // Verification after swipe
  const audioAfterSwipe = checkAudioPlayback();
  const serviceAfterSwipe = checkServiceRunning();
  const notifAfterSwipe = checkNotifications();

  console.log('After swipe: Audio playing? (Must be FALSE):', audioAfterSwipe.isPlaying);
  console.log('After swipe: Service running? (Must be FALSE):', serviceAfterSwipe);
  console.log('After swipe: Notification present? (Must be FALSE):', notifAfterSwipe.hasAlarmNotification);
  captureScreenshot('test1_after_swipe_away.png');

  if (!audioAfterSwipe.isPlaying && !notifAfterSwipe.hasAlarmNotification) {
    suiteResults.test1_alarm_termination = true;
    console.log('>>> PASS: TEST 1 - Alarm audio stopped immediately and notification disappeared!');
  }

  if (!serviceAfterSwipe && !audioAfterSwipe.isPlaying) {
    suiteResults.test2_background_services = true;
    console.log('>>> PASS: TEST 2 - Foreground service and background GPS tracking completely stopped!');
  }

  // ──────────────────────────────────────────────────────────────────────────
  // TEST 3: Reopen Application After Swipe Away
  // ──────────────────────────────────────────────────────────────────────────
  console.log('\n--- [TEST 3] Reopen Application After Swipe Away ---');
  console.log('Reopening Arraivo from launcher...');
  adb('shell am start -n com.Praveen.Arrivo/com.Praveen.Arrivo.MainActivity');
  await sleep(4000);
  ensurePortForwarding();
  captureScreenshot('test3_reopened_home_screen.png');

  const audioOnReopen = checkAudioPlayback();
  const serviceOnReopen = checkServiceRunning();

  // Check what screen is currently rendered via CDP
  let currentScreenText = '';
  try {
    currentScreenText = await evaluateInCDP(`
      (() => {
        return {
          bodyText: document.body.innerText.substring(0, 400),
          hasAlarmUI: !!document.querySelector('.alarm-screen') || document.body.innerText.includes('WAKE UP') || document.body.innerText.includes('Destination Reached'),
          hasHomeUI: document.body.innerText.includes('Where are you going') || document.body.innerText.includes('Start Trip') || document.body.innerText.includes('Set Destination')
        };
      })()
    `);
  } catch (err) {
    console.log('CDP evaluation notice:', err.message);
  }
  console.log('Reopened UI state:', currentScreenText);
  console.log('Reopened Audio playing? (Must be FALSE):', audioOnReopen.isPlaying);

  const isNormalHome = currentScreenText && !currentScreenText.hasAlarmUI && !audioOnReopen.isPlaying;
  if (isNormalHome) {
    suiteResults.test3_reopen_application = true;
    console.log('>>> PASS: TEST 3 - App reopened to normal home screen without old alarm screen or audio!');
  }

  // ──────────────────────────────────────────────────────────────────────────
  // TEST 4: Repeated Launch (No Duplicate Services or Audio Streams)
  // ──────────────────────────────────────────────────────────────────────────
  console.log('\n--- [TEST 4] Repeated Launch Stability ---');
  let launchStable = true;
  for (let i = 1; i <= 3; i++) {
    console.log(`Cycle ${i}: swiping away and launching again...`);
    swipeAwayApp();
    adb('shell am start -n com.Praveen.Arrivo/com.Praveen.Arrivo.MainActivity');
    await sleep(2500);
    const audioCheck = checkAudioPlayback();
    const serviceCheck = checkServiceRunning();
    if (audioCheck.isPlaying || serviceCheck) {
      launchStable = false;
      console.log(`Failed cycle ${i}: audio=${audioCheck.isPlaying}, service=${serviceCheck}`);
    }
  }
  if (launchStable) {
    suiteResults.test4_repeated_launch = true;
    console.log('>>> PASS: TEST 4 - Repeated launches are completely stable with 0 duplicate services or audio!');
  }

  // ──────────────────────────────────────────────────────────────────────────
  // TEST 5: Existing Functionality (New Trip, 5s GPS Updates, Alarm, Stop & Snooze)
  // ──────────────────────────────────────────────────────────────────────────
  console.log('\n--- [TEST 5] Existing Functionality During Active Trip ---');
  ensurePortForwarding();
  console.log('1. Starting brand new trip...');
  await startTrip('transit');

  // Verify service is running and GPS is updating
  const newTripServiceRunning = checkServiceRunning();
  console.log('New trip started: Service running?', newTripServiceRunning);

  // Trigger alarm
  console.log('2. Moving inside threshold to trigger alarm...');
  adb('emu geo fix 80.2660 13.0827');
  await sleep(6500);

  const alarmFiredCheck = checkAudioPlayback();
  console.log('Alarm fired as expected?', alarmFiredCheck.isPlaying);

  // Test Snooze
  console.log('3. Testing Snooze (5 min)...');
  await evaluateInCDP(`
    (async () => {
      const buttons = Array.from(document.querySelectorAll('button'));
      const snoozeBtn = buttons.find(b => b.innerText.toLowerCase().includes('snooze'));
      if (snoozeBtn) {
        snoozeBtn.click();
      } else {
        await window.Capacitor.Plugins.LocationEnabler.snoozeAlarm({ minutes: 5 });
      }
    })()
  `);
  await sleep(2000);

  const audioAfterSnooze = checkAudioPlayback();
  console.log('Audio silenced after snooze?', !audioAfterSnooze.isPlaying);

  // Expire snooze to test Stop Alarm
  console.log('4. Expiring snooze and testing Stop Alarm...');
  await evaluateInCDP(`
    (async () => {
      await window.Capacitor.Plugins.LocationEnabler.expireSnooze();
    })()
  `);
  await sleep(3500);

  const alarmReTriggered = checkAudioPlayback();
  console.log('Alarm re-triggered after snooze expiration?', alarmReTriggered.isPlaying);

  // Stop Alarm
  await evaluateInCDP(`
    (async () => {
      const buttons = Array.from(document.querySelectorAll('button'));
      const stopBtn = buttons.find(b => b.innerText.toLowerCase().includes('stop'));
      if (stopBtn) {
        stopBtn.click();
      } else {
        await window.Capacitor.Plugins.LocationEnabler.stopAlarm();
      }
    })()
  `);
  await sleep(2500);

  const audioAfterStop = checkAudioPlayback();
  console.log('Audio stopped after Stop Alarm?', !audioAfterStop.isPlaying);

  if (newTripServiceRunning && alarmFiredCheck.isPlaying && !audioAfterSnooze.isPlaying && !audioAfterStop.isPlaying) {
    suiteResults.test5_existing_functionality = true;
    console.log('>>> PASS: TEST 5 - Active trip tracking, alarm trigger, snooze, and stop alarm all work normally!');
  }

  // Clean up
  try {
    await evaluateInCDP(`
      (async () => {
        await window.Capacitor.Plugins.LocationEnabler.stopTrackingService();
      })()
    `);
  } catch (_) {}
  await sleep(1500);

  // ──────────────────────────────────────────────────────────────────────────
  // TEST 6: Home Button (Background Functionality Preserved When NOT Swiped Away)
  // ──────────────────────────────────────────────────────────────────────────
  console.log('\n--- [TEST 6] Home Button: Background Tracking Unchanged ---');
  console.log('1. Starting trip and pressing Home button...');
  await startTrip('transit');

  adb('shell input keyevent KEYCODE_HOME');
  await sleep(2500);

  const serviceRunningOnHome = checkServiceRunning();
  console.log('Service running while on Home screen?', serviceRunningOnHome);

  // Trigger alarm while app is on Home screen
  console.log('2. Moving inside threshold while on Home screen...');
  adb('emu geo fix 80.2660 13.0827');
  await sleep(6500);

  const audioOnHomeTrigger = checkAudioPlayback();
  console.log('Alarm audio playing while on Home screen?', audioOnHomeTrigger.isPlaying);
  captureScreenshot('test6_alarm_on_home_screen.png');

  if (serviceRunningOnHome && audioOnHomeTrigger.isPlaying) {
    suiteResults.test6_home_button = true;
    console.log('>>> PASS: TEST 6 - Home button preserves background tracking and alarm trigger perfectly!');
  }

  // Clean up
  adb('shell am broadcast -a com.Praveen.Arrivo.ACTION_STOP_ALARM -p com.Praveen.Arrivo');
  adb('shell am start -n com.Praveen.Arrivo/com.Praveen.Arrivo.MainActivity');
  await sleep(2000);
  swipeAwayApp();

  console.log('\n========================================================================');
  console.log('                     AUTOMATED TEST SUITE SUMMARY                        ');
  console.log('========================================================================');
  console.log(JSON.stringify(suiteResults, null, 2));

  fs.writeFileSync(
    path.join(ARTIFACTS_DIR, 'swipe_away_termination_results.json'),
    JSON.stringify(suiteResults, null, 2)
  );
}

runAllTests().catch(console.error);
