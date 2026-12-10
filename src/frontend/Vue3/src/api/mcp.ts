import client from './client'
import type {
  McpAuditRecord,
  McpCallBody,
  McpCallResult,
  McpServerStatus,
  McpTool,
} from '@/types'

export async function listMcpServers(refresh = false): Promise<McpServerStatus[]> {
  return client.get<McpServerStatus[]>(
    `/api/mcp/servers${refresh ? '?refresh=true' : ''}`,
  )
}

export async function listMcpTools(refresh = false): Promise<McpTool[]> {
  return client.get<McpTool[]>(`/api/mcp/tools${refresh ? '?refresh=true' : ''}`)
}

export async function callMcpTool(body: McpCallBody): Promise<McpCallResult> {
  return client.post<McpCallResult>('/api/mcp/call', body)
}

export async function listMcpAudit(limit = 100): Promise<McpAuditRecord[]> {
  return client.get<McpAuditRecord[]>(`/api/mcp/audit?limit=${limit}`)
}

/**
 * Parse the JSON object a user typed for a tool call.
 *
 * Kept as a pure helper so the view stays thin and the rule (object only, no
 * arrays / primitives) is unit-testable without a browser.
 */
export function parseArguments(text: string): Record<string, unknown> {
  const trimmed = text.trim()
  if (!trimmed) {
    return {}
  }
  let parsed: unknown
  try {
    parsed = JSON.parse(trimmed)
  } catch {
    throw new Error('参数不是合法 JSON')
  }
  if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
    throw new Error('参数必须是 JSON 对象')
  }
  return parsed as Record<string, unknown>
}
