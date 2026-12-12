import type { TraceTaskEvent } from '@/types'

/** One row of the stage waterfall rendered by the Trace view. */
export interface WaterfallRow {
  id: string
  label: string
  status: string
  latencyMs: number
  offsetMs: number
  offsetPct: number
  widthPct: number
}

function eventNumber(event: TraceTaskEvent, key: string): number {
  const value = event.data?.[key]
  const parsed = typeof value === 'number' ? value : Number(value)
  return Number.isFinite(parsed) ? parsed : 0
}

/** Sum the latency of every recorded `stage` event. */
export function stageTotalMs(events: TraceTaskEvent[]): number {
  return events
    .filter((event) => event.type === 'stage')
    .reduce((total, event) => total + eventNumber(event, 'latency_ms'), 0)
}

/**
 * Turn `stage` events into sequentially laid-out waterfall rows.
 *
 * The events only carry their own duration, so offsets are accumulated in the
 * order they were recorded.  Bar widths are relative to the larger of the
 * reported task total and the accumulated stage sum, clamped to a visible
 * minimum so a 1 ms stage is still drawn.
 */
export function buildStageWaterfall(
  events: TraceTaskEvent[],
  totalMs?: number | null,
): WaterfallRow[] {
  const stages = events.filter((event) => event.type === 'stage' && event.node)
  let cursor = 0
  const rows: WaterfallRow[] = stages.map((event) => {
    const latencyMs = eventNumber(event, 'latency_ms')
    const row: WaterfallRow = {
      id: event.id,
      label: event.node as string,
      status: event.status ?? 'ok',
      latencyMs,
      offsetMs: cursor,
      offsetPct: 0,
      widthPct: 0,
    }
    cursor += latencyMs
    return row
  })

  const span = Math.max(Number(totalMs ?? 0) || 0, cursor, 1)
  for (const row of rows) {
    row.offsetPct = Math.min(100, (row.offsetMs / span) * 100)
    row.widthPct = Math.max(1.5, Math.min(100, (row.latencyMs / span) * 100))
  }
  return rows
}

/** Reported task wall-clock total, falling back to the stage sum. */
export function traceTotalMs(events: TraceTaskEvent[]): number {
  const finished = events.find((event) => event.type === 'task_finished')
  if (finished) {
    const reported = eventNumber(finished, 'total_ms')
    if (reported > 0) return reported
  }
  return stageTotalMs(events)
}

export function formatTokens(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return '—'
  return new Intl.NumberFormat('en-US').format(Math.round(value))
}

export function formatCost(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return '—'
  if (value === 0) return '$0.0000'
  return `$${value.toFixed(value < 0.01 ? 6 : 4)}`
}

export function formatMs(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return '—'
  if (value < 1000) return `${value.toFixed(1)} ms`
  return `${(value / 1000).toFixed(2)} s`
}

/** Human label for a task event type. */
export function eventLabel(type: string): string {
  switch (type) {
    case 'task_started':
      return '任务开始'
    case 'task_finished':
      return '任务完成'
    case 'task_failed':
      return '任务失败'
    case 'stage':
      return '节点执行'
    default:
      return type
  }
}
