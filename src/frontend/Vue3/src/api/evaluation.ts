import client from './client'
import type {
  EvaluationCaseList,
  EvaluationRun,
  EvaluationRunCreate,
  EvaluationRunDetail,
  EvaluationRunList,
  EvaluationSummary,
  EvaluationSystem,
} from '@/types'

export async function getEvaluationSummary(): Promise<EvaluationSummary> {
  return client.get<EvaluationSummary>('/api/evaluation/summary')
}

export async function getEvaluationSystems(): Promise<EvaluationSystem[]> {
  return client.get<EvaluationSystem[]>('/api/evaluation/systems')
}

export async function createEvaluationRun(
  body: EvaluationRunCreate,
): Promise<EvaluationRun> {
  return client.post<EvaluationRun>('/api/evaluation/runs', body)
}

export interface EvaluationRunQuery {
  limit?: number
  offset?: number
  status?: string
}

export async function getEvaluationRuns(
  query: EvaluationRunQuery = {},
): Promise<EvaluationRunList> {
  const params = new URLSearchParams()
  if (query.limit != null) params.set('limit', String(query.limit))
  if (query.offset != null) params.set('offset', String(query.offset))
  if (query.status) params.set('status', query.status)
  const qs = params.toString()
  return client.get<EvaluationRunList>(`/api/evaluation/runs${qs ? `?${qs}` : ''}`)
}

export async function getEvaluationRun(runId: string): Promise<EvaluationRunDetail> {
  return client.get<EvaluationRunDetail>(
    `/api/evaluation/runs/${encodeURIComponent(runId)}`,
  )
}

export interface EvaluationCaseQuery {
  failed_only?: boolean
  limit?: number
  offset?: number
}

export async function getEvaluationCases(
  runId: string,
  query: EvaluationCaseQuery = {},
): Promise<EvaluationCaseList> {
  const params = new URLSearchParams()
  if (query.failed_only) params.set('failed_only', 'true')
  if (query.limit != null) params.set('limit', String(query.limit))
  if (query.offset != null) params.set('offset', String(query.offset))
  const qs = params.toString()
  return client.get<EvaluationCaseList>(
    `/api/evaluation/runs/${encodeURIComponent(runId)}/cases${qs ? `?${qs}` : ''}`,
  )
}
