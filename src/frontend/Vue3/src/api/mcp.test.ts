import { describe, expect, it } from 'vitest'
import { parseArguments } from './mcp'

describe('parseArguments', () => {
  it('treats empty input as an empty object', () => {
    expect(parseArguments('')).toEqual({})
    expect(parseArguments('   ')).toEqual({})
  })

  it('parses a JSON object', () => {
    expect(parseArguments('{"sql":"SELECT 1","max_rows":5}')).toEqual({
      sql: 'SELECT 1',
      max_rows: 5,
    })
  })

  it('rejects invalid JSON', () => {
    expect(() => parseArguments('{not json')).toThrow('参数不是合法 JSON')
  })

  it('rejects arrays and primitives', () => {
    expect(() => parseArguments('[]')).toThrow('参数必须是 JSON 对象')
    expect(() => parseArguments('42')).toThrow('参数必须是 JSON 对象')
    expect(() => parseArguments('null')).toThrow('参数必须是 JSON 对象')
  })
})
