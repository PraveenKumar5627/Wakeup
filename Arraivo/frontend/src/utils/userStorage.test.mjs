/**
 * Unit tests for userStorage utility
 */
import {
  getSavedUsername,
  saveUsername,
  clearSavedUsername,
  hasSavedUsername,
  USERNAME_STORAGE_KEY,
  LEGACY_STORAGE_KEY,
} from './userStorage.js';

// Polyfill mock localStorage for node environment
const storageMock = (() => {
  let store = {};
  return {
    getItem: (key) => store[key] || null,
    setItem: (key, value) => {
      store[key] = String(value);
    },
    removeItem: (key) => {
      delete store[key];
    },
    clear: () => {
      store = {};
    },
  };
})();

globalThis.localStorage = storageMock;

function assert(condition, message) {
  if (!condition) {
    console.error(`❌ FAIL: ${message}`);
    process.exit(1);
  }
  console.log(`✅ PASS: ${message}`);
}

console.log('--- Running userStorage Tests ---');

// 1. Initial empty storage
clearSavedUsername();
assert(getSavedUsername() === null, 'Initial state: getSavedUsername returns null');
assert(hasSavedUsername() === false, 'Initial state: hasSavedUsername returns false');

// 2. Reject empty and whitespace names
assert(saveUsername('') === false, 'Empty string rejected');
assert(saveUsername('   ') === false, 'Whitespace-only string rejected');
assert(saveUsername(null) === false, 'Null rejected');
assert(saveUsername(undefined) === false, 'Undefined rejected');
assert(getSavedUsername() === null, 'Storage remains empty after invalid submissions');

// 3. Save valid username with padding
assert(saveUsername('  Praveen  ') === true, 'Valid name with spaces saved successfully');
assert(getSavedUsername() === 'Praveen', 'getSavedUsername returns trimmed username');
assert(hasSavedUsername() === true, 'hasSavedUsername returns true');
assert(localStorage.getItem(USERNAME_STORAGE_KEY) === 'Praveen', 'Primary key arraivo_username stored correctly');
assert(localStorage.getItem(LEGACY_STORAGE_KEY) === 'Praveen', 'Legacy key arrivo_user_name synchronized');

// 4. Update username (e.g. Magesh)
assert(saveUsername('Magesh') === true, 'Updated username Magesh saved');
assert(getSavedUsername() === 'Magesh', 'Updated username retrieved correctly');

// 5. Clear username
assert(clearSavedUsername() === true, 'clearSavedUsername returns true');
assert(getSavedUsername() === null, 'getSavedUsername returns null after clear');
assert(hasSavedUsername() === false, 'hasSavedUsername returns false after clear');

// 6. Legacy key fallback
localStorage.setItem(LEGACY_STORAGE_KEY, 'LegacyUser');
assert(getSavedUsername() === 'LegacyUser', 'Legacy key fallback supported for existing users');
clearSavedUsername();

console.log('--- All userStorage Tests Passed! ---');
