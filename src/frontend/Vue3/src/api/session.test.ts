import { describe, expect, it } from 'vitest'

import {
  TOKEN_STORAGE_KEY,
  authHeaders,
  clearToken,
  getToken,
  saveToken,
} from './session'
import type { TokenStorage } from './session'

class MemoryStorage implements TokenStorage {
  private readonly data = new Map<string, string>()

  getItem(key: string): string | null {
    return this.data.has(key) ? (this.data.get(key) as string) : null
  }

  setItem(key: string, value: string): void {
    this.data.set(key, value)
  }

  removeItem(key: string): void {
    this.data.delete(key)
  }
}

class BrokenStorage implements TokenStorage {
  getItem(): string | null {
    throw new Error('blocked')
  }

  setItem(): void {
    throw new Error('quota')
  }

  removeItem(): void {
    throw new Error('blocked')
  }
}

describe('token session storage', () => {
  it('round-trips a token and trims surrounding whitespace', () => {
    const storage = new MemoryStorage()
    expect(getToken(storage)).toBeNull()

    saveToken('  tok-123  ', storage)
    expect(storage.getItem(TOKEN_STORAGE_KEY)).toBe('tok-123')
    expect(getToken(storage)).toBe('tok-123')
  })

  it('ignores blank tokens instead of storing "undefined"', () => {
    const storage = new MemoryStorage()
    saveToken('', storage)
    saveToken('   ', storage)
    expect(storage.getItem(TOKEN_STORAGE_KEY)).toBeNull()
  })

  it('treats a blank stored value as logged out', () => {
    const storage = new MemoryStorage()
    storage.setItem(TOKEN_STORAGE_KEY, '   ')
    expect(getToken(storage)).toBeNull()
  })

  it('clears the token on logout', () => {
    const storage = new MemoryStorage()
    saveToken('tok-123', storage)
    clearToken(storage)
    expect(getToken(storage)).toBeNull()
  })

  it('never throws when the browser blocks storage', () => {
    const storage = new BrokenStorage()
    expect(getToken(storage)).toBeNull()
    expect(() => saveToken('tok-123', storage)).not.toThrow()
    expect(() => clearToken(storage)).not.toThrow()
    expect(getToken(null)).toBeNull()
  })

  it('builds an Authorization header only when a token exists', () => {
    expect(authHeaders(null)).toEqual({})
    expect(authHeaders('   ')).toEqual({})
    expect(authHeaders('tok-123')).toEqual({ Authorization: 'Bearer tok-123' })
  })
})
