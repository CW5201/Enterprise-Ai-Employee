<template>
  <div>
    <div class="page-head">
      <div>
        <h1 class="page-title">任务中心</h1>
        <div class="page-sub">
          启动可暂停/恢复的工作流，跟踪每个运行的事件、审批与结果
        </div>
      </div>
      <div class="head-actions">
        <el-select v-model="statusFilter" size="small" class="status-select" @change="loadRuns()">
          <el-option label="全部状态" value="" />
          <el-option label="运行中" value="running" />
          <el-option label="等待审批" value="waiting_approval" />
          <el-option label="已完成" value="succeeded" />
          <el-option label="失败" value="failed" />
          <el-option label="已取消" value="cancelled" />
        </el-select>
        <el-button size="small" :loading="loading" @click="reload()">刷新</el-button>
      </div>
    </div>

    <el-alert
      v-if="loadError"
      :title="`工作流数据加载失败：${loadError}`"
      type="error"
      :closable="false"
      show-icon
      class="mb-4"
    />
    <el-alert
      v-else-if="!loading && definitions.length === 0"
      title="工作流中心未启用（WORKFLOWS_ENABLED=false）"
      description="在 config/settings.yaml 设置 workflows.enabled=true（或环境变量 WORKFLOWS_ENABLED=true）后，这里会显示内置工作流。"
      type="info"
      :closable="false"
      show-icon
      class="mb-4"
    />

    <div v-if="definitions.length" class="definition-grid">
      <div
        v-for="definition in definitions"
        :key="definition.qualified_name"
        class="panel definition-card"
        :data-testid="`workflow-card-${definition.key}`"
      >
        <div class="definition-head">
          <div>
            <div class="definition-name">{{ definition.name }}</div>
            <div class="muted">{{ definition.qualified_name }}</div>
          </div>
          <el-button
            size="small"
            type="primary"
            :data-testid="`workflow-start-${definition.key}`"
            @click="openStart(definition)"
          >
            启动
          </el-button>
        </div>
        <div class="definition-desc">{{ definition.description }}</div>
        <div class="step-chips">
          <el-tag v-for="step in definition.steps" :key="step.id" size="small" type="info">
            {{ step.id }} · {{ step.skill }}
          </el-tag>
        </div>
      </div>
    </div>

    <div class="panel runs-panel">
      <div class="panel-head">
        <span class="subhead">运行记录</span>
        <span class="muted">{{ runs.length }} 条</span>
      </div>
      <el-table v-if="runs.length" :data="runs" size="small" row-key="id" data-testid="runs-table">
        <el-table-column label="创建时间" width="180">
          <template #default="{ row }">{{ fmtTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column prop="workflow_name" label="工作流" min-width="150" show-overflow-tooltip />
        <el-table-column label="状态" width="110">
          <template #default="{ row }">
            <el-tag size="small" :type="statusTag(row.status)">
              {{ statusText(row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="当前步骤" width="130">
          <template #default="{ row }">{{ row.current_step || '—' }}</template>
        </el-table-column>
        <el-table-column prop="requested_by" label="发起人" width="120" />
        <el-table-column label="结束时间" width="180">
          <template #default="{ row }">{{ fmtTime(row.completed_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="230" fixed="right">
          <template #default="{ row }">
            <el-button size="small" text @click="openDetail(row)">详情</el-button>
            <el-button
              v-if="canResume(row.status)"
              size="small"
              text
              type="primary"
              @click="act(() => resumeRun(row.id))"
            >
              恢复
            </el-button>
            <el-button
              v-if="canCancel(row.status)"
              size="small"
              text
              type="danger"
              @click="act(() => cancelRun(row.id))"
            >
              取消
            </el-button>
            <el-button
              v-if="canRetry(row.status)"
              size="small"
              text
              @click="act(() => retryRun(row.id))"
            >
              重试
            </el-button>
          </template>
        </el-table-column>
      </el-table>
      <div v-else-if="!loading" class="panel-empty">暂无运行记录</div>
    </div>

    <el-dialog v-model="startVisible" :title="startTitle" width="560px">
      <div class="dialog-body">
        <div class="subhead">输入参数（JSON 对象）</div>
        <el-input
          v-model="startInputs"
          type="textarea"
          :rows="6"
          placeholder='{"question": "本周销售周报"}'
          data-testid="workflow-inputs"
        />
        <div class="muted">
          提示：包含邮件、日程等写操作的高风险步骤会在执行前自动进入审批队列。
        </div>
        <div v-if="startError" class="panel-error">{{ startError }}</div>
      </div>
      <template #footer>
        <el-button size="small" @click="startVisible = false">取消</el-button>
        <el-button
          size="small"
          type="primary"
          :loading="starting"
          data-testid="workflow-submit"
          @click="submitStart"
        >
          启动运行
        </el-button>
      </template>
    </el-dialog>

    <el-drawer v-model="detailVisible" title="运行详情" size="640px" @closed="stopStream()">
      <div v-if="selected" class="detail-body">
        <div class="detail-title-row">
          <el-tag size="small" :type="statusTag(selected.status)">
            {{ statusText(selected.status) }}
          </el-tag>
          <span class="muted">{{ selected.workflow_name }} · {{ selected.id }}</span>
        </div>
        <div class="detail-grid">
          <div><span class="label">当前步骤</span>{{ selected.current_step || '—' }}</div>
          <div><span class="label">发起人</span>{{ selected.requested_by || '—' }}</div>
          <div><span class="label">线程 ID</span>{{ selected.thread_id }}</div>
          <div><span class="label">重试来源</span>{{ selected.retry_of || '—' }}</div>
          <div><span class="label">创建时间</span>{{ fmtTime(selected.created_at) }}</div>
          <div><span class="label">结束时间</span>{{ fmtTime(selected.completed_at) }}</div>
        </div>
        <el-alert
          v-if="selected.error"
          :title="`运行失败：${selected.error}`"
          type="error"
          :closable="false"
          show-icon
          class="mb-3"
        />
        <div class="detail-actions">
          <el-button v-if="canResume(selected.status)" size="small" type="primary" @click="resumeSelected">
            恢复运行
          </el-button>
          <el-button v-if="canCancel(selected.status)" size="small" type="danger" text @click="cancelSelected">
            取消
          </el-button>
          <el-button v-if="canRetry(selected.status)" size="small" @click="retrySelected">
            重试
          </el-button>
          <el-button v-if="selected.status === 'waiting_approval'" size="small" text @click="goApprovals">
            去审批中心
          </el-button>
          <span v-if="streaming" class="live-dot">实时事件跟踪中…</span>
          <span v-else-if="streamError" class="panel-error">{{ streamError }}</span>
        </div>

        <div class="subhead">输入</div>
        <pre class="code-block">{{ pretty(selected.inputs) }}</pre>
        <div class="subhead">结果</div>
        <pre class="code-block">{{ pretty(selected.results) }}</pre>

        <div class="subhead">事件时间线</div>
        <el-timeline v-if="events.length" class="event-timeline">
          <el-timeline-item
            v-for="event in events"
            :key="event.id"
            :timestamp="fmtTime(event.created_at)"
            :type="eventTag(event.type)"
          >
            <div class="event-row">
              <el-tag size="small" :type="eventTag(event.type)">{{ event.type }}</el-tag>
              <span v-if="event.step_id" class="muted">步骤 {{ event.step_id }}</span>
              <span v-if="event.status" class="muted">· {{ event.status }}</span>
            </div>
            <pre v-if="Object.keys(event.data).length" class="code-block event-data">{{ pretty(event.data) }}</pre>
          </el-timeline-item>
        </el-timeline>
        <div v-else class="panel-empty">暂无事件</div>
      </div>
    </el-drawer>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { parseSkillInputs } from '@/api/skills'
import {
  canCancel,
  canResume,
  canRetry,
  cancelRun,
  getRun,
  listEvents,
  listRuns,
  listWorkflows,
  retryRun,
  resumeRun,
  startRun,
  statusTag,
  statusText,
  streamRunEvents,
} from '@/api/workflows'
import type {
  WorkflowDefinition,
  WorkflowEventRecord,
  WorkflowRunRecord,
} from '@/types'

const route = useRoute()
const router = useRouter()

const loading = ref(true)
const loadError = ref('')
const definitions = ref<WorkflowDefinition[]>([])
const runs = ref<WorkflowRunRecord[]>([])
const statusFilter = ref('')

const startVisible = ref(false)
const startTarget = ref<WorkflowDefinition | null>(null)
const startInputs = ref('{}')
const starting = ref(false)
const startError = ref('')

const detailVisible = ref(false)
const selected = ref<WorkflowRunRecord | null>(null)
const events = ref<WorkflowEventRecord[]>([])
const streaming = ref(false)
const streamError = ref('')
let controller: AbortController | null = null

const startTitle = computed(() =>
  startTarget.value ? `启动：${startTarget.value.name}` : '启动工作流',
)

function fmtTime(value: string | null | undefined): string {
  if (!value) return '—'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString()
}

function pretty(value: unknown): string {
  try {
    return JSON.stringify(value ?? {}, null, 2)
  } catch {
    return String(value)
  }
}

function eventTag(type: string): 'success' | 'warning' | 'danger' | 'info' {
  if (type.includes('failed') || type.includes('cancelled')) return 'danger'
  if (type.includes('approval')) return 'warning'
  if (type.includes('succeeded')) return 'success'
  return 'info'
}

async function load() {
  loading.value = true
  try {
    ;[definitions.value, runs.value] = await Promise.all([listWorkflows(), listRuns()])
    loadError.value = ''
  } catch (err) {
    loadError.value = err instanceof Error ? err.message : String(err)
  } finally {
    loading.value = false
  }
}

async function loadRuns() {
  try {
    runs.value = await listRuns({ status: statusFilter.value || null })
    loadError.value = ''
  } catch (err) {
    loadError.value = err instanceof Error ? err.message : String(err)
  }
}

async function reload() {
  await load()
  if (selected.value) {
    await refreshSelected()
  }
}

function upsertRun(run: WorkflowRunRecord) {
  const index = runs.value.findIndex((item) => item.id === run.id)
  if (index >= 0) runs.value[index] = run
  else runs.value.unshift(run)
}

function openStart(definition: WorkflowDefinition) {
  startTarget.value = definition
  startInputs.value = '{}'
  startError.value = ''
  startVisible.value = true
}

async function submitStart() {
  if (!startTarget.value) return
  starting.value = true
  startError.value = ''
  try {
    const inputs = parseSkillInputs(startInputs.value)
    const run = await startRun(startTarget.value.key, inputs)
    upsertRun(run)
    startVisible.value = false
    await openDetail(run)
    if (run.status === 'waiting_approval') {
      ElMessage.warning('该运行包含高风险步骤，请先到审批中心通过审批')
    }
  } catch (err) {
    startError.value = err instanceof Error ? err.message : String(err)
  } finally {
    starting.value = false
  }
}

async function openDetail(run: WorkflowRunRecord) {
  selected.value = run
  events.value = []
  streamError.value = ''
  detailVisible.value = true
  try {
    events.value = await listEvents(run.id)
  } catch {
    // The SSE stream replays events too; a failed snapshot is not fatal.
  }
  if (!isTerminal(run.status)) {
    startStream(run.id)
  }
}

async function refreshSelected() {
  if (!selected.value) return
  try {
    const run = await getRun(selected.value.id)
    selected.value = run
    upsertRun(run)
  } catch {
    // keep the last snapshot
  }
}

function startStream(id: string) {
  stopStream()
  controller = new AbortController()
  streaming.value = true
  void streamRunEvents(
    id,
    {
      onFrame(frame) {
        if (frame.type === 'workflow_event' && frame.event) {
          if (!events.value.some((item) => item.id === frame.event!.id)) {
            events.value.push(frame.event)
          }
          return
        }
        if (frame.run) {
          selected.value = frame.run
          upsertRun(frame.run)
          if (frame.type === 'run_finished') streaming.value = false
        }
      },
      onError(err) {
        streamError.value = err.message
        streaming.value = false
      },
      onDone() {
        streaming.value = false
      },
    },
    controller.signal,
  )
}

function stopStream() {
  controller?.abort()
  controller = null
  streaming.value = false
}

function isTerminal(status: string): boolean {
  return status === 'succeeded' || status === 'failed' || status === 'cancelled'
}

function resumeSelected() {
  if (selected.value) void act(() => resumeRun(selected.value!.id))
}

function cancelSelected() {
  if (selected.value) void act(() => cancelRun(selected.value!.id))
}

function retrySelected() {
  if (selected.value) void act(() => retryRun(selected.value!.id))
}

async function act(operation: () => Promise<WorkflowRunRecord>) {
  try {
    const run = await operation()
    upsertRun(run)
    if (selected.value?.id === run.id) {
      selected.value = run
      if (!isTerminal(run.status)) startStream(run.id)
    }
    ElMessage.success('操作已提交')
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : String(err))
  }
}

function goApprovals() {
  detailVisible.value = false
  void router.push('/approvals')
}

onMounted(async () => {
  await load()
  const key = typeof route.query.workflow === 'string' ? route.query.workflow : ''
  if (key) {
    const definition = definitions.value.find((item) => item.key === key)
    if (definition) openStart(definition)
  }
})

onBeforeUnmount(() => stopStream())
</script>

<style scoped>
.mb-4 {
  margin-bottom: var(--eae-space-4);
}

.mb-3 {
  margin-bottom: var(--eae-space-3);
}

.status-select {
  width: 130px;
  margin-right: var(--eae-space-2);
}

.definition-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
  gap: var(--eae-space-3);
  margin-bottom: var(--eae-space-4);
}

.definition-card {
  padding: var(--eae-space-3) var(--eae-space-4);
}

.definition-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--eae-space-2);
}

.definition-name {
  font-size: 15px;
  font-weight: 600;
  color: var(--eae-text-primary);
}

.definition-desc {
  margin: var(--eae-space-2) 0;
  color: var(--eae-text-secondary);
  font-size: 13px;
}

.step-chips {
  display: flex;
  flex-wrap: wrap;
  gap: var(--eae-space-1);
}

.runs-panel {
  padding: var(--eae-space-3) var(--eae-space-4) var(--eae-space-4);
}

.panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: var(--eae-space-2);
}

.dialog-body,
.detail-body {
  display: flex;
  flex-direction: column;
  gap: var(--eae-space-2);
}

.detail-title-row {
  display: flex;
  align-items: center;
  gap: var(--eae-space-2);
}

.detail-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: var(--eae-space-2);
  font-size: 13px;
}

.detail-grid .label {
  display: inline-block;
  min-width: 76px;
  color: var(--eae-text-secondary);
}

.detail-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--eae-space-2);
  margin: var(--eae-space-2) 0;
}

.live-dot {
  color: var(--eae-primary);
  font-size: 12px;
}

.event-row {
  display: flex;
  align-items: center;
  gap: var(--eae-space-2);
}

.event-data {
  margin-top: var(--eae-space-1);
  max-height: 160px;
  overflow: auto;
}

.event-timeline {
  padding-left: var(--eae-space-1);
}

.muted {
  color: var(--eae-text-secondary);
  font-size: 12px;
}

.panel-error {
  color: var(--el-color-danger);
  font-size: 13px;
}
</style>
