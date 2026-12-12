import { describe, expect, it } from 'vitest'
import {
  buildStageWaterfall,
  eventLabel,
  formatCost,
  formatMs,
  formatTokens,
  stageTotalMs,
  traceTotalMs,
} from './trace'
import type { TraceTaskEvent } from '@/types'

function event(
  id: string,
  type: string,
  node: string | null,
  data: Record<string, unknown> = {},
  status = 'ok',
): TraceTaskEvent {
  return {
    id,
    request_id: 'req-1',
    task: 'q',
    type,
    node,
    status,
    data,
    created_at: '2026-12-12T08:00:00Z',
  }
}

describe('buildStageWaterfall', () => {
  it('lays stages out sequentially and sizes bars against the total', () => {
    const rows = buildStageWaterfall(
      [
        event('1', 'stage', 'intent', { latency_ms: 100 }),
        event('2', 'stage', 'routing', { latency_ms: 300 }),
        event('3', 'stage', 'answer_generation', { latency_ms: 600 }),
      ],
      1000,
    )

    expect(rows.map((row) => row.label)).toEqual([
      'intent',
      'routing',
      'answer_generation',
    ])
    expect(rows[0].offsetMs).toBe(0)
    expect(rows[1].offsetMs).toBe(100)
    expect(rows[2].offsetMs).toBe(400)
    expect(rows[0].offsetPct).toBeCloseTo(0)
    expect(rows[1].offsetPct).toBeCloseTo(10)
    expect(rows[2].widthPct).toBeCloseTo(60)
  })

  it('uses the stage sum when no total is reported', () => {
    const rows = buildStageWaterfall([
      event('1', 'stage', 'intent', { latency_ms: 50 }),
      event('2', 'stage', 'routing', { latency_ms: 50 }),
    ])
    expect(rows[1].offsetPct).toBeCloseTo(50)
    expect(rows[1].widthPct).toBeCloseTo(50)
  })

  it('ignores non-stage events and stages without a node', () => {
    const rows = buildStageWaterfall([
      event('1', 'task_started', null, {}),
      event('2', 'stage', null, { latency_ms: 5 }),
      event('3', 'stage', 'sql_execution', { latency_ms: 20 }),
    ])
    expect(rows).toHaveLength(1)
    expect(rows[0].label).toBe('sql_execution')
  })

  it('keeps an errored stage visible', () => {
    const rows = buildStageWaterfall(
      [event('1', 'stage', 'answer_generation', { latency_ms: 0 }, 'error')],
      10,
    )
    expect(rows[0].status).toBe('error')
    expect(rows[0].widthPct).toBeGreaterThanOrEqual(1.5)
  })
})

describe('trace totals', () => {
  it('sums stage latency only', () => {
    const events = [
      event('1', 'stage', 'intent', { latency_ms: 12 }),
      event('2', 'stage', 'routing', { latency_ms: 8 }),
      event('3', 'task_finished', null, { total_ms: 999 }),
    ]
    expect(stageTotalMs(events)).toBe(20)
  })

  it('prefers the reported task total and falls back to the stage sum', () => {
    expect(
      traceTotalMs([
        event('1', 'stage', 'intent', { latency_ms: 12 }),
        event('2', 'task_finished', null, { total_ms: 40 }),
      ]),
    ).toBe(40)
    expect(
      traceTotalMs([event('1', 'stage', 'intent', { latency_ms: 12 })]),
    ).toBe(12)
  })
})

describe('format helpers', () => {
  it('formats tokens with thousands separators', () => {
    expect(formatTokens(1500)).toBe('1,500')
    expect(formatTokens(0)).toBe('0')
    expect(formatTokens(null)).toBe('—')
  })

  it('formats cost with more precision for sub-cent values', () => {
    expect(formatCost(0)).toBe('$0.0000')
    expect(formatCost(0.002)).toBe('$0.002000')
    expect(formatCost(1.23456)).toBe('$1.2346')
    expect(formatCost(undefined)).toBe('—')
  })

  it('formats milliseconds and seconds', () => {
    expect(formatMs(42.25)).toBe('42.3 ms')
    expect(formatMs(1500)).toBe('1.50 s')
    expect(formatMs(null)).toBe('—')
  })

  it('labels known task event types and passes others through', () => {
    expect(eventLabel('task_started')).toBe('任务开始')
    expect(eventLabel('task_finished')).toBe('任务完成')
    expect(eventLabel('custom')).toBe('custom')
  })
})
