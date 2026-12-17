/**
 * Auth store (Phase 7.3).
 *
 * Owns the three facts the SPA needs: the active mode (`off` / `optional` /
 * `required`), the caller projection, and the bearer token.  The token itself
 * lives in `api/session.ts` (localStorage); this store is the reactive view of
 * it plus the login / logout lifecycle.
 *
 * Legacy behaviour is preserved: with `EAE_AUTH_MODE=off` nothing is required,
 * no token is stored and the router never redirects.
 */

import { computed, ref } from 'vue'
import { defineStore } from 'pinia'

import * as authApi from '@/api/auth'
import type { AuthMode, AuthUser } from '@/api/auth'
import { clearToken, getToken, saveToken } from '@/api/session'

function message(err: unknown, fallback: string): string {
  return err instanceof Error && err.message ? err.message : fallback
}

export const useAuthStore = defineStore('auth', () => {
  const token = ref<string | null>(getToken())
  const user = ref<AuthUser | null>(null)
  const mode = ref<AuthMode>('off')
  const required = ref(false)
  const initialized = ref(false)
  const loading = ref(false)
  const error = ref('')

  // One in-flight bootstrap shared by the router guard and the app shell,
  // otherwise every navigation would hit /api/auth/status again.
  let bootstrapPromise: Promise<void> | null = null

  // The server only projects a user for a valid token, so the user is the
  // authoritative "signed in" signal; the token is only what we send back.
  const authenticated = computed(() => Boolean(user.value))
  const isOpenMode = computed(() => !required.value)
  const displayName = computed(
    () => user.value?.display_name || user.value?.username || '',
  )
  const primaryRole = computed(() => authApi.primaryRole(user.value))
  const canWrite = computed(() => {
    if (!user.value) return !required.value
    return user.value.is_superuser || user.value.permissions.includes('tasks:write')
  })

  function applyToken(next: string | null): void {
    token.value = next
    if (next) saveToken(next)
    else clearToken()
  }

  async function bootstrap(force = false): Promise<void> {
    if (initialized.value && !force) return
    if (bootstrapPromise) return bootstrapPromise

    bootstrapPromise = (async () => {
      loading.value = true
      try {
        const status = await authApi.getAuthStatus()
        mode.value = status.mode
        required.value = status.required
        user.value = status.user
        if (!status.authenticated) {
          // Expired / revoked / never issued: drop the dead string so the
          // interceptor stops sending it.
          applyToken(null)
        }
        error.value = ''
      } catch (err) {
        // API unreachable: do not lock the user out of a static shell. The
        // data views already render their own connection errors.
        mode.value = 'off'
        required.value = false
        error.value = message(err, '无法连接认证服务')
      } finally {
        initialized.value = true
        loading.value = false
        bootstrapPromise = null
      }
    })()
    return bootstrapPromise
  }

  async function login(username: string, password: string): Promise<boolean> {
    loading.value = true
    error.value = ''
    try {
      const response = await authApi.login(username.trim(), password)
      applyToken(response.access_token)
      user.value = response.user
      // The login response is authoritative for identity; a second status
      // probe confirms the mode so an `off` API never keeps a session.
      const status = await authApi.getAuthStatus()
      mode.value = status.mode
      required.value = status.required
      if (status.user) user.value = status.user
      initialized.value = true
      return true
    } catch (err) {
      error.value = message(err, '登录失败')
      applyToken(null)
      user.value = null
      return false
    } finally {
      loading.value = false
    }
  }

  async function logout(): Promise<void> {
    // Revoke server-side first (best effort), then clear locally so the UI is
    // never stuck in a half-logged-in state when the API is down.
    try {
      if (token.value) await authApi.logout()
    } catch {
      // Ignore: local logout below is what the user asked for.
    } finally {
      applyToken(null)
      user.value = null
      error.value = ''
    }
  }

  /** Called by the axios interceptor after it clears the dead token. */
  function handleUnauthorized(): void {
    token.value = null
    user.value = null
  }

  return {
    token,
    user,
    mode,
    required,
    initialized,
    loading,
    error,
    authenticated,
    isOpenMode,
    displayName,
    primaryRole,
    canWrite,
    bootstrap,
    login,
    logout,
    handleUnauthorized,
  }
})
