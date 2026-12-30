const ACCESS_TOKEN_KEY = 'jansetu_staff_access_token'
const SESSION_EXPIRED_EVENT = 'jansetu:staff-session-expired'

export function getAccessToken() {
  try {
    return window.sessionStorage.getItem(ACCESS_TOKEN_KEY)
  } catch {
    return null
  }
}

export function saveAccessToken(token) {
  if (!token || typeof token !== 'string') {
    throw new Error('Authentication response did not contain an access token.')
  }
  try {
    window.sessionStorage.setItem(ACCESS_TOKEN_KEY, token)
  } catch {
    throw new Error('SESSION_STORAGE_UNAVAILABLE')
  }
}

export function clearStaffSession() {
  try {
    window.sessionStorage.removeItem(ACCESS_TOKEN_KEY)
  } catch {
    // Continue clearing in-memory application state if browser storage is unavailable.
  }
}

export function notifyStaffSessionExpired() {
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new Event(SESSION_EXPIRED_EVENT))
  }
}

export function getStaffSessionExpiredEventName() {
  return SESSION_EXPIRED_EVENT
}
