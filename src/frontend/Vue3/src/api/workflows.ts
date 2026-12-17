import client, { apiUrl, notifyUnauthorized } from './client'
import { authHeaders } from './session'
import type {
  WorkflowDefinition,
  WorkflowEventRecord,
  WorkflowRunRecord,
  WorkflowRunStatus,
  WorkflowStreamFrame,
} from '@/types'

// --- lifecycle helpers (pure, unit-tested) ---------------------------------

export function isTerminalStatus(status: WorkflowRunStatus): boolean {
  return status === 'succeeded' || status === 'failed' || status === 'cancelled'
}

export function canResume(status: WorkflowRunStatus): boolean {
  return status === 'waiting_approval' || status === 'running'
}

export function canCancel(status: WorkflowRunStatus): boolean {
  return !isTerminalStatus(status)
}

export function canRetry(status: WorkflowRunStatus): boolean {
  return status === 'failed' || status === 'cancelled'
}

export function statusText(status: WorkflowRunStatus): string {
  if (status === 'pending') return '等待中'
  if (status === 'running') return '运行中'
  if (status === 'waiting_approval') return '等待审批'
  if (status === 'succeeded') return '已完成'
  if (status === 'failed') return '失败'
  if (status === 'cancelled') return '已取消'
  return status
}

export function statusTag(
  status: WorkflowRunStatus,
): 'success' | 'warning' | 'danger' | 'info' {
  if (status === 'succeeded') return 'success'
  if (status === 'waiting_approval') return 'warning'
  if (status === 'running' || status === 'pending') return 'info'
  if (status === 'failed') return 'danger'
  return 'info'
}

// --- REST -------------------------------------------------------------------

export async function listWorkflows(): Promise<WorkflowDefinition[]> {
  return client.get<WorkflowDefinition[]>('/api/workflows')
}

export interface ListRunsOptions {
  status?: WorkflowRunStatus | null
  workflowKey?: string | null
  limit?: number
  offset?: number
}

export async function listRuns(
  options: ListRunsOptions = {},
): Promise<WorkflowRunRecord[]> {
  const params = new URLSearchParams({
    limit: String(options.limit ?? 100),
    offset: String(options.offset ?? 0),
  })
  if (options.status) params.set('status', options.status)
  if (options.workflowKey) params.set('workflow_key', options.workflowKey)
  return client.get<WorkflowRunRecord[]>(
    `/api/workflows/runs?${params.toString()}`,
  )
}

export async function startRun(
  key: string,
  inputs: Record<string, unknown> = {},
  idempotencyKey?: string,
): Promise<WorkflowRunRecord> {
  const headers = idempotencyKey
    ? { 'Idempotency-Key': idempotencyKey }
    : undefined
  return client.post<WorkflowRunRecord>(
    `/api/workflows/${encodeURIComponent(key)}/runs`,
    { inputs },
    headers,
  )
}

export async function getRun(id: string): Promise<WorkflowRunRecord> {
  return client.get<WorkflowRunRecord>(
    `/api/workflows/runs/${encodeURIComponent(id)}`,
  )
}

export async function listEvents(
  id: string,
  limit = 500,
): Promise<WorkflowEventRecord[]> {
  return client.get<WorkflowEventRecord[]>(
    `/api/workflows/runs/${encodeURIComponent(id)}/events?limit=${limit}`,
  )
}

export async function resumeRun(id: string): Promise<WorkflowRunRecord> {
  return client.post<WorkflowRunRecord>(
    `/api/workflows/runs/${encodeURIComponent(id)}/resume`,
  )
}

export async function cancelRun(id: string): Promise<WorkflowRunRecord> {
  return client.post<WorkflowRunRecord>(
    `/api/workflows/runs/${encodeURIComponent(id)}/cancel`,
  )
}

export async function retryRun(id: string): Promise<WorkflowRunRecord> {
  return client.post<WorkflowRunRecord>(
    `/api/workflows/runs/${encodeURIComponent(id)}/retry`,
  )
}

// --- SSE --------------------------------------------------------------------

export interface WorkflowStreamHandlers {
  onFrame: (frame: WorkflowStreamFrame) => void
  onError: (err: Error) => void
  onDone: () => void
}

/** Parse one `data: {...}` SSE frame into a workflow frame, or null. */
export function parseWorkflowStreamFrame(frame: string): WorkflowStreamFrame | null {
  const dataLines = frame
    .split('\n')
    .filter((line) => line.startsWith('data:'))
    .map((line) => line.slice(5).trim())
    .filter(Boolean)
  if (!dataLines.length) return null
  try {
    return JSON.parse(dataLines.join('\n')) as WorkflowStreamFrame
  } catch {
    return null
  }
}

/**
 * Follow `GET /api/workflows/runs/{id}/events/stream` with fetch + a
 * ReadableStream.  The server replays existing events, then polls until the
 * run reaches a terminal status, so the Task Center needs no manual refresh.
 */
export async function streamRunEvents(
  id: string,
  handlers: WorkflowStreamHandlers,
  signal?: AbortSignal,
): Promise<void> {
  let resp: Response
  try {
    resp = await fetch(
      apiUrl(`/api/workflows/runs/${encodeURIComponent(id)}/events/stream`),
      { headers: { Accept: 'text/event-stream', ...authHeaders() }, signal },
    )
  } catch (err) {
    if ((err as Error).name !== 'AbortError') {
      handlers.onError(err instanceof Error ? err : new Error(String(err)))
    }
    handlers.onDone()
    return
  }

  if (!resp.ok || !resp.body) {
    if (resp.status === 401) notifyUnauthorized()
    handlers.onError(new Error(`workflow stream failed (${resp.status})`))
    handlers.onDone()
    return
  }

  const reader = resp.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      let sep: number
      while ((sep = buffer.indexOf('\n\n')) !== -1) {
        const frame = buffer.slice(0, sep)
        buffer = buffer.slice(sep + 2)
        const parsed = parseWorkflowStreamFrame(frame)
        if (parsed) handlers.onFrame(parsed)
      }
    }
  } catch (err) {
    if ((err as Error).name !== 'AbortError') {
      handlers.onError(err instanceof Error ? err : new Error(String(err)))
    }
  } finally {
    handlers.onDone()
  }
}
