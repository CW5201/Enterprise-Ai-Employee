import client, { apiUrl, notifyUnauthorized } from './client'
import { authHeaders } from './session'
import type { ReportDetail, ReportRecord } from '@/types'

export async function listReports(): Promise<ReportRecord[]> {
  return client.get<ReportRecord[]>('/api/reports')
}

export async function getReport(id: string): Promise<ReportDetail> {
  return client.get<ReportDetail>(`/api/reports/${id}`)
}

/**
 * Download a stored report as a Blob (Phase 7.3).
 *
 * A plain `<a href>` cannot carry an `Authorization` header, so once
 * `EAE_AUTH_MODE=required` the old download link would be an anonymous 401.
 * Fetching the same URL with the token and saving the blob keeps the endpoint
 * and its response unchanged.
 */
export async function downloadReport(id: string): Promise<Blob> {
  const response = await fetch(apiUrl(`/api/reports/${id}/download`), {
    headers: authHeaders(),
  })
  if (response.status === 401) notifyUnauthorized()
  if (!response.ok) {
    throw new Error(`下载失败（${response.status}）`)
  }
  return response.blob()
}

/** Trigger a browser save for an in-memory blob (no server round-trip). */
export function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename
  anchor.rel = 'noopener'
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
  // Revoke on the next task so Safari has time to start the download.
  setTimeout(() => URL.revokeObjectURL(url), 0)
}
