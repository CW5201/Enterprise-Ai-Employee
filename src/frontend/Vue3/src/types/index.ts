/** Shared response types, mirroring src/core/state.py + Phase 4/5 surfaces. */

// --- Tool / evidence ---

export interface ToolCallRecord {
  tool: string
  ok: boolean
  input: Record<string, unknown>
  error?: string | null
  evidence_ref?: string | null
  duration_ms: number
  audit_id: string
}

export interface SQLResultPayload {
  sql: string
  columns: string[]
  rows: unknown[][]
  row_count: number
  execution_time_ms: number
  truncated: boolean
}

export interface EvidenceItem {
  evidence_id: string
  source_type: 'duckdb' | 'milvus' | 'fake' | 'rag' | 'sql' | 'kg' | 'analysis' | string
  source_ref: string
  content?: string
  payload: Record<string, unknown>
  score?: number | null
  metadata: Record<string, unknown>
}

// --- Chat / pipeline ---

export type VerificationStatus = 'supported' | 'unsupported' | 'conflict'

export interface VerificationResult {
  claim_id: string
  claim_type?: string
  supported: boolean
  support_score?: number
  evidence_ids?: string[]
  conflict: boolean
  status: VerificationStatus
  verifier_type?: string
  reason?: string
  computed_value?: unknown
  claimed_value?: unknown
}

export interface VerificationSummary {
  supported_claims?: number
  unsupported_claims?: number
  conflicts?: number
  total?: number
  [key: string]: number | undefined
}

export interface ChatResponse {
  request_id: string
  answer: string
  intent: string
  route: string
  sql: string
  evidence: EvidenceItem[]
  tool_calls: ToolCallRecord[]
  status: string
  latency: Record<string, number>
  sources: Array<Record<string, unknown>>
  verification: VerificationResult[]
  verification_summary: VerificationSummary
  guard: Record<string, unknown>
}

// --- SSE stream events ---

export type StreamEventType =
  | 'task_started'
  | 'routing'
  | 'tool_started'
  | 'tool_completed'
  | 'verification'
  | 'answer'
  | 'guard'
  | 'completed'
  | 'error'

export interface StreamEvent {
  type: StreamEventType | string
  timestamp: string
  step: string
  status: string
  payload: Record<string, unknown>
}

// --- Health ---

export interface HealthResponse {
  status: string
  llm?: string
  embedding?: string
  milvus?: string
  milvus_details?: Record<string, unknown>
  database?: string
}

// --- Tasks ---

export type TaskStatus =
  | 'pending'
  | 'running'
  | 'completed'
  | 'failed'
  | string

export interface TaskRecord {
  id: string
  question: string
  status: TaskStatus
  created_at: string
  completed_at?: string | null
  latency_ms?: number | null
  route?: string
  answer?: string
}

export interface TaskCreateBody {
  question: string
}

// --- Knowledge ---

export interface KnowledgeDocument {
  id: string
  title: string
  department: string
  source: string
  effective_date?: string | null
  synthetic: boolean
}

// --- Reports ---
// Reports are assembled server-side from a completed run (answer + evidence +
// verification verdicts) and stored by /api/reports.

export interface ReportRecord {
  id: string
  title: string
  question: string
  request_id: string
  created_at: string
  format: string
  content_chars: number
  evidence_count: number
  supported_claims: number
  unsupported_claims: number
  conflicts: number
}

export interface ReportDetail extends ReportRecord {
  markdown: string
}

// --- MCP Tool Center ---

export type McpRiskLevel = 'low' | 'medium' | 'high' | string

export interface McpServerStatus {
  name: string
  transport: string
  enabled: boolean
  reachable: boolean
  tool_count: number
  error?: string | null
}

export interface McpTool {
  server: string
  name: string
  qualified_name: string
  description: string
  input_schema: Record<string, unknown>
  risk_level: McpRiskLevel
  permissions: string[]
}

export interface McpCallBody {
  server: string
  tool: string
  arguments: Record<string, unknown>
}

export interface McpCallResult {
  server: string
  tool: string
  ok: boolean
  data: unknown
  error?: string | null
  duration_ms: number
  attempts: number
  risk_level: McpRiskLevel
}

export interface McpAuditRecord {
  ts: number
  server: string
  tool: string
  ok: boolean
  error?: string | null
  duration_ms: number
  attempts: number
  risk_level: McpRiskLevel
  circuit_open: boolean
  user?: string | null
  input: unknown
}

// --- Enterprise Skill Center (Phase 3.3) ---

export type SkillRiskLevel = 'low' | 'medium' | 'high' | string

export type SkillRunStatus =
  | 'succeeded'
  | 'failed'
  | 'approval_required'
  | 'partial'
  | string

export type SkillStepStatus =
  | 'succeeded'
  | 'failed'
  | 'skipped'
  | 'approval_required'
  | string

export interface SkillStepDefinition {
  id: string
  capability: string
  description: string
  risk_level: SkillRiskLevel
  requires_approval: boolean
  required: boolean
  on_missing: string
  on_error: string
}

export interface SkillDefinition {
  name: string
  version: string
  qualified_name: string
  description: string
  status: string
  risk_level: SkillRiskLevel
  effective_risk: SkillRiskLevel
  requires_approval: boolean
  permissions: string[]
  tags: string[]
  input_schema: Record<string, unknown>
  output_schema: Record<string, unknown>
  created_at: number
  published_at: number
  steps: SkillStepDefinition[]
}

export interface SkillRunBody {
  inputs: Record<string, unknown>
  version?: string | null
}

export interface SkillApproval {
  approved: boolean
  approval_id?: string | null
  reason?: string
  metadata?: Record<string, unknown>
}

export interface SkillStepResult {
  step_id: string
  capability: string
  status: SkillStepStatus
  ok: boolean
  risk_level: SkillRiskLevel
  data: unknown
  error?: string | null
  duration_ms: number
  approval?: SkillApproval | null
}

export interface SkillRunResult {
  run_id: string
  skill: string
  version: string
  qualified_name: string
  status: SkillRunStatus
  ok: boolean
  steps: SkillStepResult[]
  output: Record<string, unknown>
  error?: string | null
  duration_ms: number
  approval_required: boolean
}

export interface SkillAuditRecord {
  ts: number
  run_id: string
  skill: string
  version: string
  step_id?: string | null
  capability?: string | null
  status: string
  ok: boolean
  risk_level?: SkillRiskLevel | null
  approval_required: boolean
  duration_ms: number
  error?: string | null
  user?: string | null
  input: unknown
}

// --- Human-in-the-loop approvals (Phase 4.1) ---

export type ApprovalStatus =
  | 'pending'
  | 'approved'
  | 'rejected'
  | 'expired'
  | string

export interface ApprovalRecord {
  id: string
  run_id: string
  skill: string
  version: string
  step_id: string
  capability: string
  risk_level: SkillRiskLevel
  status: ApprovalStatus
  requested_by?: string | null
  department_id?: string | null
  reason: string
  payload: Record<string, unknown>
  decided_by?: string | null
  decided_at?: string | null
  comment: string
  expires_at?: string | null
  created_at: string
  expired: boolean
}

// --- Resumable workflows (Phase 4.2 / 4.3) ---

export type WorkflowRunStatus =
  | 'pending'
  | 'running'
  | 'waiting_approval'
  | 'succeeded'
  | 'failed'
  | 'cancelled'
  | string

export interface WorkflowStepDefinition {
  id: string
  skill: string
  version?: string | null
  description: string
  inputs: Record<string, unknown>
  when?: unknown
  on_error: string
}

export interface WorkflowDefinition {
  key: string
  name: string
  version: number
  qualified_name: string
  description: string
  steps: WorkflowStepDefinition[]
}

export interface WorkflowRunRecord {
  id: string
  workflow_key: string
  workflow_name: string
  definition_version: number
  status: WorkflowRunStatus
  current_step?: string | null
  thread_id: string
  idempotency_key?: string | null
  retry_of?: string | null
  inputs: Record<string, unknown>
  results: Record<string, unknown>
  error?: string | null
  requested_by?: string | null
  department_id?: string | null
  created_at: string
  updated_at: string
  completed_at?: string | null
}

export interface WorkflowEventRecord {
  id: string
  run_id: string
  type: string
  step_id?: string | null
  status?: string | null
  data: Record<string, unknown>
  created_at: string
}

export type WorkflowStreamFrameType =
  | 'workflow_event'
  | 'run_status'
  | 'run_finished'
  | 'run_missing'
  | string

export interface WorkflowStreamFrame {
  type: WorkflowStreamFrameType
  event?: WorkflowEventRecord
  run?: WorkflowRunRecord
  run_id?: string
}

// --- Agent Trace / cost aggregation (Phase 5.2 / 5.3) ---

export interface TraceModelCall {
  id: string
  request_id: string
  task?: string | null
  node?: string | null
  model: string
  provider: string
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
  cost_usd: number
  latency_ms?: number | null
  attempts: number
  fallback_from?: string | null
  offline: boolean
  estimated_tokens: boolean
  created_at: string
}

export interface TraceToolInvocation {
  id: string
  request_id: string
  task?: string | null
  tool: string
  ok: boolean
  error?: string | null
  duration_ms?: number | null
  audit_id?: string | null
  evidence_ref?: string | null
  created_at: string
}

export interface TraceTaskEvent {
  id: string
  request_id: string
  task?: string | null
  type: string
  node?: string | null
  status?: string | null
  data: Record<string, unknown>
  created_at: string
}

export interface TraceCostSummary {
  calls: number
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
  cost_usd: number
  by_model: Record<string, { calls?: number; total_tokens?: number; cost_usd?: number }>
}

export interface TaskTrace {
  request_id: string
  enabled: boolean
  events: TraceTaskEvent[]
  model_calls: TraceModelCall[]
  tool_invocations: TraceToolInvocation[]
  costs: TraceCostSummary
}

// --- Graph ---
export interface GraphEntity {
  id: string
  name: string
  type: string
  properties?: Record<string, unknown>
}

export interface GraphRelation {
  source: string
  type: string
  target: string
}

// --- Evaluation ---

export interface EvaluationMetrics {
  tasks?: number
  task_success_rate?: number
  answer_exact?: number
  route_accuracy?: number
  tool_f1?: number
  plan_exact_match?: number
  evidence_attribution_accuracy?: number
  error_rate?: number
  llm_calls_avg?: number
  latency_total_ms_mean?: number
  latency_total_ms_p50?: number
  latency_total_ms_p95?: number
  [key: string]: number | undefined
}

export interface EvaluationEntry {
  metrics: EvaluationMetrics
  config: Record<string, unknown>
}

export interface EvaluationSummary {
  baselines: Record<string, EvaluationEntry>
  ablations: Record<string, EvaluationEntry>
  verification: Record<string, Record<string, number>>
  available: boolean
  report_path?: string | null
  report_excerpt?: string | null
}

/** A Phase 5 system that a task-ified run can execute (Phase 6.5). */
export interface EvaluationSystem {
  name: string
  kind: string
  description: string
}

export type EvaluationRunStatus =
  | 'queued'
  | 'running'
  | 'completed'
  | 'failed'
  | (string & {})

export interface EvaluationCase {
  id: string
  case_index: number
  task_id: string
  task_type?: string | null
  difficulty?: string | null
  success: boolean
  route_correct: boolean
  tool_f1?: number | null
  answer_exact: boolean
  any_error: boolean
  latency_ms?: number | null
  failure_categories: unknown[]
  expected: Record<string, unknown>
  predicted: Record<string, unknown>
  errors: unknown[]
  created_at: string
}

export interface EvaluationRunSummary {
  tasks?: number
  overall?: EvaluationMetrics
  by_task_type?: Record<string, EvaluationMetrics>
  by_difficulty?: Record<string, EvaluationMetrics>
  [key: string]: unknown
}

export interface EvaluationRun {
  id: string
  system: string
  kind: string
  dataset: string
  status: EvaluationRunStatus
  offline: boolean
  task_limit: number
  total_tasks: number
  completed_tasks: number
  failed_tasks: number
  progress: number
  summary: EvaluationRunSummary
  error?: string | null
  requested_by?: string | null
  created_at: string
  started_at?: string | null
  completed_at?: string | null
}

export interface EvaluationRunDetail extends EvaluationRun {
  failure_count: number
  failures: EvaluationCase[]
}

export interface EvaluationRunList {
  items: EvaluationRun[]
  total: number
}

export interface EvaluationCaseList {
  items: EvaluationCase[]
  total: number
  failed_only: boolean
}

export interface EvaluationRunCreate {
  system?: string
  limit?: number
  offline?: boolean
}

// --- Analytics ---

export interface AnalyticsKPI {
  label: string
  value: number | string
  unit?: string
  delta?: number | null
}

export interface AnalyticsSummary {
  available: boolean
  reason?: string
  kpis?: AnalyticsKPI[]
}

export interface TrendPoint {
  month: string
  total: number
}

export interface TopEntry {
  name: string
  total: number
}

export interface AnalyticsTrends {
  available: boolean
  reason?: string
  monthly_sales?: TrendPoint[]
  top_suppliers?: TopEntry[]
  top_customers?: TopEntry[]
  order_stats?: {
    total: number
    credit_notes: number
    first_invoice: string
    last_invoice: string
  }
}
