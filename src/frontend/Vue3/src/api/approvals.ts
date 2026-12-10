import client from './client'
import type { ApprovalRecord, ApprovalStatus } from '@/types'

export async function listApprovals(
  status?: ApprovalStatus | null,
  limit = 200,
): Promise<ApprovalRecord[]> {
  const params = new URLSearchParams({ limit: String(limit) })
  if (status) {
    params.set('status', status)
  }
  return client.get<ApprovalRecord[]>(`/api/approvals?${params.toString()}`)
}

export async function getApproval(id: string): Promise<ApprovalRecord> {
  return client.get<ApprovalRecord>(`/api/approvals/${encodeURIComponent(id)}`)
}

export async function approveApproval(
  id: string,
  comment = '',
): Promise<ApprovalRecord> {
  return client.post<ApprovalRecord>(
    `/api/approvals/${encodeURIComponent(id)}/approve`,
    { comment },
  )
}

export async function rejectApproval(
  id: string,
  comment = '',
): Promise<ApprovalRecord> {
  return client.post<ApprovalRecord>(
    `/api/approvals/${encodeURIComponent(id)}/reject`,
    { comment },
  )
}

/**
 * Whether a row still accepts a decision.
 *
 * Kept as a pure helper so the view stays thin and the rule is unit-testable:
 * only `pending` rows are decidable, and the backend still enforces the
 * four-eyes rule (a requester cannot approve their own request).
 */
export function isDecidable(status: ApprovalStatus): boolean {
  return status === 'pending'
}
