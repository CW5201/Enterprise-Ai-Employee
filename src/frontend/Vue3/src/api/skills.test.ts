import { describe, expect, it } from 'vitest'
import { parseSkillInputs } from './skills'

describe('parseSkillInputs', () => {
  it('treats empty input as an empty object', () => {
    expect(parseSkillInputs('')).toEqual({})
    expect(parseSkillInputs('   ')).toEqual({})
  })

  it('parses a JSON object', () => {
    expect(parseSkillInputs('{"top_n":5,"send_email":false}')).toEqual({
      top_n: 5,
      send_email: false,
    })
  })

  it('rejects invalid JSON', () => {
    expect(() => parseSkillInputs('{not json')).toThrow('参数不是合法 JSON')
  })

  it('rejects arrays and primitives', () => {
    expect(() => parseSkillInputs('[]')).toThrow('参数必须是 JSON 对象')
    expect(() => parseSkillInputs('42')).toThrow('参数必须是 JSON 对象')
    expect(() => parseSkillInputs('null')).toThrow('参数必须是 JSON 对象')
  })
})
