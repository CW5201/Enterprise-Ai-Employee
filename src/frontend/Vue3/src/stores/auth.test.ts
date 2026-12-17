import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('@/api/auth', () => ({
  getAuthStatus: vi.fn(),
  login: vi.fn(),
  logout: vi.fn(),
  getMe: vi.fn(),
  primaryRole: (user: { is_superuser: boolean; roles: string[] } | null) => {
    if (!user) return ''
    if (user.is_superuser) return 'admin'
    return user.roles[0] ?? ''
  },
}))

import * as authApi from '@/api/auth'
import type { AuthStatus, AuthUser } from '@/api/auth'
import { useAuthStore } from './auth'

const admin: AuthUser = {
  id: 'u-1',
  username: 'demo-admin',
  email: 'admin@example.com',
  display_name: 'Demo Admin',
  department_id: null,
  status: 'active',
  is_superuser: true,
  roles: ['admin'],
  permissions: ['tasks:read', 'tasks:write'],
}

const approver: AuthUser = {
  ...admin,
  id: 'u-2',
  username: 'demo-approver',
  display_name: 'Demo Approver',
  is_superuser: false,
  roles: ['employee'],
  permissions: ['tasks:read', 'tasks:write'],
}

function status(partial: Partial<AuthStatus>): AuthStatus {
  return {
    mode: 'off',
    required: false,
    authenticated: false,
    user: null,
    ...partial,
  }
}

describe('auth store', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.mocked(authApi.getAuthStatus).mockReset()
    vi.mocked(authApi.login).mockReset()
    vi.mocked(authApi.logout).mockReset()
  })

  it('keeps the legacy open behaviour when the API reports mode=off', async () => {
    vi.mocked(authApi.getAuthStatus).mockResolvedValue(status({}))

    const auth = useAuthStore()
    await auth.bootstrap()

    expect(auth.mode).toBe('off')
    expect(auth.required).toBe(false)
    expect(auth.authenticated).toBe(false)
    expect(auth.isOpenMode).toBe(true)
    // Open mode still allows writes: that is the pre-Phase-7 behaviour.
    expect(auth.canWrite).toBe(true)
  })

  it('flags required + anonymous so the router guard sends /login', async () => {
    vi.mocked(authApi.getAuthStatus).mockResolvedValue(
      status({ mode: 'required', required: true }),
    )

    const auth = useAuthStore()
    await auth.bootstrap()

    expect(auth.required).toBe(true)
    expect(auth.authenticated).toBe(false)
    expect(auth.isOpenMode).toBe(false)
    expect(auth.canWrite).toBe(false)
  })

  it('adopts an existing session token from the status probe', async () => {
    vi.mocked(authApi.getAuthStatus).mockResolvedValue(
      status({ mode: 'required', required: true, authenticated: true, user: admin }),
    )

    const auth = useAuthStore()
    await auth.bootstrap()

    expect(auth.authenticated).toBe(true)
    expect(auth.displayName).toBe('Demo Admin')
    expect(auth.primaryRole).toBe('admin')
  })

  it('login stores the token and the caller, login failure clears both', async () => {
    const auth = useAuthStore()
    vi.mocked(authApi.getAuthStatus).mockResolvedValue(
      status({ mode: 'required', required: true, authenticated: true, user: approver }),
    )
    vi.mocked(authApi.login).mockResolvedValue({
      access_token: 'tok-approver',
      token_type: 'bearer',
      expires_at: '2026-01-01T00:00:00Z',
      user: approver,
    })

    await expect(auth.login('demo-approver', 'secret')).resolves.toBe(true)
    expect(auth.token).toBe('tok-approver')
    expect(auth.user?.username).toBe('demo-approver')
    expect(auth.authenticated).toBe(true)
    expect(auth.error).toBe('')

    vi.mocked(authApi.login).mockRejectedValueOnce(
      new Error('请求失败（401）：invalid username or password'),
    )
    await expect(auth.login('demo-approver', 'wrong')).resolves.toBe(false)
    expect(auth.token).toBeNull()
    expect(auth.user).toBeNull()
    expect(auth.error).toContain('401')
  })

  it('logout revokes server-side then clears local state', async () => {
    const auth = useAuthStore()
    vi.mocked(authApi.getAuthStatus).mockResolvedValue(
      status({ mode: 'required', required: true, authenticated: true, user: admin }),
    )
    vi.mocked(authApi.login).mockResolvedValue({
      access_token: 'tok-admin',
      token_type: 'bearer',
      expires_at: '2026-01-01T00:00:00Z',
      user: admin,
    })
    await auth.login('demo-admin', 'secret')
    expect(auth.authenticated).toBe(true)

    await auth.logout()
    expect(authApi.logout).toHaveBeenCalledTimes(1)
    expect(auth.token).toBeNull()
    expect(auth.user).toBeNull()
  })

  it('logout still clears locally when the API is unreachable', async () => {
    const auth = useAuthStore()
    vi.mocked(authApi.getAuthStatus).mockResolvedValue(
      status({ mode: 'required', required: true, authenticated: true, user: admin }),
    )
    vi.mocked(authApi.login).mockResolvedValue({
      access_token: 'tok-admin',
      token_type: 'bearer',
      expires_at: '2026-01-01T00:00:00Z',
      user: admin,
    })
    await auth.login('demo-admin', 'secret')
    vi.mocked(authApi.logout).mockRejectedValue(new Error('network down'))

    await auth.logout()
    expect(auth.token).toBeNull()
    expect(auth.user).toBeNull()
  })

  it('a 401 clears the session without touching the mode', async () => {
    const auth = useAuthStore()
    vi.mocked(authApi.getAuthStatus).mockResolvedValue(
      status({ mode: 'required', required: true, authenticated: true, user: admin }),
    )
    await auth.bootstrap()
    expect(auth.authenticated).toBe(true)

    auth.handleUnauthorized()
    expect(auth.authenticated).toBe(false)
    expect(auth.required).toBe(true)
    expect(auth.mode).toBe('required')
  })

  it('does not lock the user out when the auth probe fails', async () => {
    vi.mocked(authApi.getAuthStatus).mockRejectedValue(new Error('connection refused'))

    const auth = useAuthStore()
    await auth.bootstrap()

    expect(auth.initialized).toBe(true)
    expect(auth.required).toBe(false)
    expect(auth.error).toContain('connection refused')
  })
})
