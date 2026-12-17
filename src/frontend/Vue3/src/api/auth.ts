/**
 * Authentication API (Phase 7.3).
 *
 * Mirrors the three backend endpoints the SPA needs:
 *
 * - `GET  /api/auth/status` public probe: `mode` / `required` / caller
 * - `POST /api/auth/login`  username + password -> opaque bearer token
 * - `GET  /api/auth/me`     token -> user projection
 * - `POST /api/auth/logout` revoke the presented token
 *
 * Every call goes through the shared axios client, so the token interceptor
 * (see `client.ts`) is the single place that attaches `Authorization`.
 */

import client from './client'

export type AuthMode = 'off' | 'optional' | 'required'

export interface AuthUser {
  id: string
  username: string
  email?: string | null
  display_name: string
  department_id?: string | null
  status: string
  is_superuser: boolean
  roles: string[]
  permissions: string[]
}

export interface AuthStatus {
  mode: AuthMode
  required: boolean
  authenticated: boolean
  user: AuthUser | null
}

export interface TokenResponse {
  access_token: string
  token_type: string
  expires_at: string
  user: AuthUser
}

export async function getAuthStatus(): Promise<AuthStatus> {
  return client.get<AuthStatus>('/api/auth/status')
}

export async function login(
  username: string,
  password: string,
): Promise<TokenResponse> {
  return client.post<TokenResponse>('/api/auth/login', { username, password })
}

export async function getMe(): Promise<AuthUser> {
  return client.get<AuthUser>('/api/auth/me')
}

export async function logout(): Promise<void> {
  await client.post<{ revoked: boolean }>('/api/auth/logout')
}

/** Roles shown in the header, e.g. `admin` or `employee`. */
export function primaryRole(user: AuthUser | null): string {
  if (!user) return ''
  if (user.is_superuser) return 'admin'
  return user.roles[0] ?? ''
}
