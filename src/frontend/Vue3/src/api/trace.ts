import client from './client'
import type {
  TaskTrace,
  TraceCostSummary,
  TraceModelCall,
  TraceTaskEvent,
  TraceToolInvocation,
} from '@/types'

export interface ModelCallQuery {
  request_id?: string
  task?: string
  model?: string
  limit?: number
  offset?: number
}

export interface ToolInvocationQuery {
  request_id?: string
  task?: string
  tool?: string
  ok?: boolean
  limit?: number
  offset?: number
}

export interface TaskEventQuery {
  request_id?: string
  task?: string
  type?: string
  limit?: number
  offset?: number
}

export interface CostQuery {
  request_id?: string
  task?: string
}

/**
 * Build a query string from defined filters only.
 *
 * Kept as a pure helper so the URL encoding / empty-value rules can be tested
 * without a running backend.
 */
export function buildTraceQuery(query: object): string {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null || value === '') continue
    params.set(key, String(value))
  }
  const rendered = params.toString()
  return rendered ? `?${rendered}` : ''
}

export async function getTaskTrace(requestId: string): Promise<TaskTrace> {
  return client.get<TaskTrace>(
    `/api/trace/tasks/${encodeURIComponent(requestId)}`,
  )
}

export async function listModelCalls(
  query: ModelCallQuery = {},
): Promise<TraceModelCall[]> {
  return client.get<TraceModelCall[]>(`/api/trace/model-calls${buildTraceQuery(query)}`)
}

export async function listToolInvocations(
  query: ToolInvocationQuery = {},
): Promise<TraceToolInvocation[]> {
  return client.get<TraceToolInvocation[]>(
    `/api/trace/tool-invocations${buildTraceQuery(query)}`,
  )
}

export async function listTaskEvents(
  query: TaskEventQuery = {},
): Promise<TraceTaskEvent[]> {
  return client.get<TraceTaskEvent[]>(`/api/trace/events${buildTraceQuery(query)}`)
}

export async function getCostSummary(query: CostQuery = {}): Promise<TraceCostSummary> {
  return client.get<TraceCostSummary>(`/api/trace/costs${buildTraceQuery(query)}`)
}
