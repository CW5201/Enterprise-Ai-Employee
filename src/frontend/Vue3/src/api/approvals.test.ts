import { describe, expect, it } from 'vitest'
import { isDecidable } from './approvals'

describe('isDecidable', () => {
  it('only pending approvals accept a decision', () => {
    expect(isDecidable('pending')).toBe(true)
    expect(isDecidable('approved')).toBe(false)
    expect(isDecidable('rejected')).toBe(false)
    expect(isDecidable('expired')).toBe(false)
  })
})
