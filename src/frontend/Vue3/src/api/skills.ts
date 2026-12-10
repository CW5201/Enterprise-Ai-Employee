import client from './client'
import type {
  SkillAuditRecord,
  SkillDefinition,
  SkillRunBody,
  SkillRunResult,
} from '@/types'

export async function listSkills(includeUnpublished = false): Promise<SkillDefinition[]> {
  const query = includeUnpublished ? '?include_unpublished=true' : ''
  return client.get<SkillDefinition[]>(`/api/skills${query}`)
}

export async function getSkill(
  name: string,
  version?: string,
): Promise<SkillDefinition> {
  const query = version ? `?version=${encodeURIComponent(version)}` : ''
  return client.get<SkillDefinition>(`/api/skills/${encodeURIComponent(name)}${query}`)
}

export async function runSkill(
  name: string,
  body: SkillRunBody,
): Promise<SkillRunResult> {
  return client.post<SkillRunResult>(
    `/api/skills/${encodeURIComponent(name)}/run`,
    body,
  )
}

export async function listSkillAudit(limit = 100): Promise<SkillAuditRecord[]> {
  return client.get<SkillAuditRecord[]>(`/api/skills/audit?limit=${limit}`)
}

/**
 * Parse the JSON object a user typed for a skill run.
 *
 * Mirrors the MCP `parseArguments` rule (object only, no arrays / primitives)
 * so the Skill Center and Tool Center behave identically.  Empty input means
 * "no inputs" and is valid for skills whose schema has no required fields.
 */
export function parseSkillInputs(text: string): Record<string, unknown> {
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
