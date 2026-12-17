import axios from 'axios'
import type { AxiosError, AxiosInstance } from 'axios'

import { clearToken, getToken } from './session'

const DEFAULT_TIMEOUT_MS = 60_000

/**
 * Auth plumbing (Phase 7.3).
 *
 * The axios client is the single place that attaches the bearer token.  A 401
 * drops the stored token and calls the handler registered by the app shell,
 * which sends the user to /login.  Registration is a callback instead of a
 * router import so `api/*` stays independent of `router/*` (no import cycle)
 * and so `EAE_AUTH_MODE=off` keeps working with no handler installed.
 */
type UnauthorizedHandler = () => void

let unauthorizedHandler: UnauthorizedHandler | null = null

export function setUnauthorizedHandler(handler: UnauthorizedHandler | null): void {
  unauthorizedHandler = handler
}

/** Fire the app's "session is gone" reaction (idempotent, safe to call twice). */
export function notifyUnauthorized(): void {
  clearToken()
  unauthorizedHandler?.()
}

/**
 * Whether a failed response should end the session.
 *
 * Login / status 401s are expected errors on the login page itself (wrong
 * password), so they must surface as a message instead of a redirect loop.
 */
export function shouldEndSession(status: number | undefined, url?: string): boolean {
  if (status !== 401) return false
  const path = url ?? ''
  return !path.includes('/api/auth/login') && !path.includes('/api/auth/status')
}

class ApiClient {
  private readonly http: AxiosInstance

  constructor(baseURL: string, timeout: number = DEFAULT_TIMEOUT_MS) {
    this.http = axios.create({ baseURL, timeout })

    this.http.interceptors.request.use((config) => {
      const token = getToken()
      if (token) config.headers.set('Authorization', `Bearer ${token}`)
      return config
    })

    this.http.interceptors.response.use(
      (response) => response,
      (error) => {
        if (
          axios.isAxiosError(error) &&
          shouldEndSession(error.response?.status, error.config?.url)
        ) {
          notifyUnauthorized()
        }
        return Promise.reject(error)
      },
    )
  }

  async get<T>(url: string): Promise<T> {
    try {
      const res = await this.http.get<T>(url)
      return res.data
    } catch (err) {
      throw normalizeError(err)
    }
  }

  async post<T>(
    url: string,
    data?: unknown,
    headers?: Record<string, string>,
  ): Promise<T> {
    try {
      const res = await this.http.post<T>(
        url,
        data,
        headers ? { headers } : undefined,
      )
      return res.data
    } catch (err) {
      throw normalizeError(err)
    }
  }
}

export class ApiError extends Error {
  readonly status?: number
  readonly detail?: string

  constructor(message: string, status?: number, detail?: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
  }
}

function normalizeError(err: unknown): Error {
  if (axios.isAxiosError(err)) {
    const axiosErr = err as AxiosError<{ detail?: string }>
    const status = axiosErr.response?.status
    const detail = axiosErr.response?.data?.detail
    return new ApiError(
      status ? `请求失败（${status}）：${detail ?? axiosErr.message}` : `网络错误：${axiosErr.message}`,
      status,
      detail,
    )
  }
  return err instanceof Error ? err : new Error(String(err))
}

/**
 * Absolute-from-root API path that honours the app's base URL.
 *
 * Used by the places that bypass axios - `fetch` for SSE and for plain
 * browser downloads (`<a href>`) - so they resolve to the same origin the
 * client talks to instead of hardcoding "/api".
 */
export function apiUrl(path: string): string {
  const base = import.meta.env.BASE_URL || '/'
  return `${base.replace(/\/$/, '')}/${path.replace(/^\//, '')}`
}

const client = new ApiClient(import.meta.env.BASE_URL || '')

export default client
