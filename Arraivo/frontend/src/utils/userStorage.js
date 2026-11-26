/**
 * Persistent Username Storage Utility for Arraivo
 * 
 * Manages local persistent storage of user display names across sessions,
 * reloads, and device restarts.
 */

export const USERNAME_STORAGE_KEY = 'arraivo_username';
export const LEGACY_STORAGE_KEY = 'arrivo_user_name';

/**
 * Retrieve saved username from persistent storage.
 * @returns {string|null} Saved username if valid, otherwise null.
 */
export function getSavedUsername() {
  try {
    const username =
      localStorage.getItem(USERNAME_STORAGE_KEY) ||
      localStorage.getItem(LEGACY_STORAGE_KEY);

    if (username && typeof username === 'string') {
      const trimmed = username.trim();
      if (trimmed.length > 0) {
        return trimmed;
      }
    }
    return null;
  } catch (err) {
    console.warn('Arraivo: Failed to read username from persistent storage:', err);
    return null;
  }
}

/**
 * Save username persistently to device storage.
 * @param {string} username - User display name to save
 * @returns {boolean} True if successfully saved, false otherwise.
 */
export function saveUsername(username) {
  if (!username || typeof username !== 'string') {
    return false;
  }

  const trimmed = username.trim();
  if (!trimmed) {
    return false;
  }

  try {
    localStorage.setItem(USERNAME_STORAGE_KEY, trimmed);
    // Maintain backward-compatibility with legacy key
    localStorage.setItem(LEGACY_STORAGE_KEY, trimmed);
    return true;
  } catch (err) {
    console.error('Arraivo: Failed to write username to persistent storage:', err);
    return false;
  }
}

/**
 * Check whether a valid username is already saved.
 * @returns {boolean}
 */
export function hasSavedUsername() {
  return getSavedUsername() !== null;
}

/**
 * Clear saved username from device storage.
 * Used for development-only testing or explicit reset.
 * @returns {boolean}
 */
export function clearSavedUsername() {
  try {
    localStorage.removeItem(USERNAME_STORAGE_KEY);
    localStorage.removeItem(LEGACY_STORAGE_KEY);
    return true;
  } catch (err) {
    console.error('Arraivo: Failed to clear username from storage:', err);
    return false;
  }
}
