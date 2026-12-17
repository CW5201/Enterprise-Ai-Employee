/**
 * Bearer-token persistence for the SPA (Phase 7.3).
 *
 * The backend issues opaque tokens (SHA-256 hashes are what PostgreSQL
 * stores); the browser only needs to keep the string and replay it in an
 * ``Authorization`` header.  Everything here is a pure function over an
 * injected storage so the behaviour is unit-testable without a browser and so
 * a disabled / quota-exceeded localStorage can never crash the app.
 *
 * ``EAE_AUTH_MODE=off`` keeps the legacy behaviour: no token is ever written,
 * so no header is added and no redirect happens.
 */

export const TOKEN_STORAGE_KEY = 'eae.token'

export interface TokenStorage {
  getItem(key: string): string | null
  setItem(key: string, value: string): void
  removeItem(key: string): void
}

/** Resolve `localStorage`, or `null` when the runtime has none (SSR / tests). */
export function defaultStorage(): TokenStorage | null {
  try {
    if (typeof localStorage === 'undefined') return null
    return localStorage
  } catch {
    // Safari private mode / blocked storage throws on access.
    return null
  }
}

function normalize(token: string | null | undefined): string | null {
  if (typeof token !== 'string') return null
  const trimmed = token.trim()
  return trimmed ? trimmed : null
}

/** Read the stored token, treating blank values as "not logged in". */
export function getToken(storage: TokenStorage | null = defaultStorage()): string | null {
  if (!storage) return null
  try {
    return normalize(storage.getItem(TOKEN_STORAGE_KEY))
  } catch {
    return null
  }
}

/** Persist a token; ignores blank input and storage failures. */
export function saveToken(
  token: string,
  storage: TokenStorage | null = defaultStorage(),
): void {
  const value = normalize(token)
  if (!value || !storage) return
  try {
    storage.setItem(TOKEN_STORAGE_KEY, value)
  } catch {
    // Quota / private mode: the in-memory store still works for this tab.
  }
}

/** Drop the token (logout, 401, or a switch back to `EAE_AUTH_MODE=off`). */
export function clearToken(storage: TokenStorage | null = defaultStorage()): void {
  if (!storage) return
  try {
    storage.removeItem(TOKEN_STORAGE_KEY)
  } catch {
    // Nothing to do: the value is already unusable to `getToken` if it throws.
  }
}

/**
 * `Authorization` header for the `fetch`-based callers (SSE, downloads).
 *
 * Returns an empty object when there is no token so callers can spread it into
 * their own headers without producing `Authorization: undefined`.
 */
export function authHeaders(
  token: string | null = getToken(),
): Record<string, string> {
  const value = normalize(token)
  return value ? { Authorization: `Bearer ${value}` } : {}
}
