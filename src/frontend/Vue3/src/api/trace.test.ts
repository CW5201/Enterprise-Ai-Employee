import { describe, expect, it } from 'vitest'
import { buildTraceQuery } from './trace'

describe('buildTraceQuery', () => {
  it('serialises defined filters', () => {
    expect(buildTraceQuery({ request_id: 'req-1', limit: 20, offset: 0 })).toBe(
      '?request_id=req-1&limit=20&offset=0',
    )
  })

  it('drops empty, null and undefined filters', () => {
    expect(
      buildTraceQuery({
        request_id: '',
        task: undefined,
        model: null,
        limit: 10,
      }),
    ).toBe('?limit=10')
  })

  it('keeps boolean false and encodes values', () => {
    expect(buildTraceQuery({ ok: false, request_id: 'a b/c' })).toBe(
      '?ok=false&request_id=a+b%2Fc',
    )
  })

  it('returns an empty string when nothing is set', () => {
    expect(buildTraceQuery({})).toBe('')
  })
})
