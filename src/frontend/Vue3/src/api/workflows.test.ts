import { describe, expect, it } from 'vitest'
import {
  canCancel,
  canResume,
  canRetry,
  isTerminalStatus,
  parseWorkflowStreamFrame,
  statusTag,
  statusText,
} from './workflows'

describe('workflow lifecycle helpers', () => {
  it('treats succeeded/failed/cancelled as terminal', () => {
    expect(isTerminalStatus('succeeded')).toBe(true)
    expect(isTerminalStatus('failed')).toBe(true)
    expect(isTerminalStatus('cancelled')).toBe(true)
    expect(isTerminalStatus('running')).toBe(false)
    expect(isTerminalStatus('waiting_approval')).toBe(false)
    expect(isTerminalStatus('pending')).toBe(false)
  })

  it('only resumable while waiting for approval or running', () => {
    expect(canResume('waiting_approval')).toBe(true)
    expect(canResume('running')).toBe(true)
    expect(canResume('pending')).toBe(false)
    expect(canResume('succeeded')).toBe(false)
  })

  it('cancels anything that is not terminal', () => {
    expect(canCancel('pending')).toBe(true)
    expect(canCancel('running')).toBe(true)
    expect(canCancel('waiting_approval')).toBe(true)
    expect(canCancel('succeeded')).toBe(false)
    expect(canCancel('failed')).toBe(false)
    expect(canCancel('cancelled')).toBe(false)
  })

  it('only retries failed or cancelled runs', () => {
    expect(canRetry('failed')).toBe(true)
    expect(canRetry('cancelled')).toBe(true)
    expect(canRetry('succeeded')).toBe(false)
    expect(canRetry('waiting_approval')).toBe(false)
  })

  it('maps statuses to Chinese labels', () => {
    expect(statusText('pending')).toBe('等待中')
    expect(statusText('running')).toBe('运行中')
    expect(statusText('waiting_approval')).toBe('等待审批')
    expect(statusText('succeeded')).toBe('已完成')
    expect(statusText('failed')).toBe('失败')
    expect(statusText('cancelled')).toBe('已取消')
    expect(statusText('custom')).toBe('custom')
  })

  it('maps statuses to Element Plus tag types', () => {
    expect(statusTag('succeeded')).toBe('success')
    expect(statusTag('waiting_approval')).toBe('warning')
    expect(statusTag('running')).toBe('info')
    expect(statusTag('pending')).toBe('info')
    expect(statusTag('failed')).toBe('danger')
    expect(statusTag('cancelled')).toBe('info')
  })
})

describe('parseWorkflowStreamFrame', () => {
  it('parses a single data line into a frame', () => {
    const frame = parseWorkflowStreamFrame(
      'data: {"type":"run_status","run":{"id":"r1"}}',
    )
    expect(frame).toEqual({ type: 'run_status', run: { id: 'r1' } })
  })

  it('joins multiple data lines', () => {
    const frame = parseWorkflowStreamFrame(
      'data: {"type":"workflow_event",\ndata: "event":{"id":"e1"}}',
    )
    expect(frame?.type).toBe('workflow_event')
    expect(frame?.event).toEqual({ id: 'e1' })
  })

  it('returns null for frames without data or invalid JSON', () => {
    expect(parseWorkflowStreamFrame(': keep-alive')).toBeNull()
    expect(parseWorkflowStreamFrame('data: not-json')).toBeNull()
    expect(parseWorkflowStreamFrame('')).toBeNull()
  })
})
