<template>
  <div>
    <div class="page-head">
      <div>
        <h1 class="page-title">Agent Trace</h1>
        <div class="page-sub">
          按任务查看模型调用、工具调用、节点瀑布与 token / 成本聚合
        </div>
      </div>
      <div class="head-actions">
        <el-input
          v-model="requestId"
          size="small"
          class="request-input"
          placeholder="输入 request_id"
          clearable
          data-testid="trace-request-id"
          @keyup.enter="load()"
        />
        <el-button
          size="small"
          type="primary"
          :loading="loading"
          data-testid="trace-query"
          @click="load()"
        >
          查询
        </el-button>
        <el-button size="small" :loading="loading" @click="load(true)">刷新</el-button>
      </div>
    </div>

    <el-alert
      v-if="error"
      :title="`Trace 加载失败：${error}`"
      type="error"
      :closable="false"
      show-icon
      class="mb-4"
    />

    <template v-if="trace">
      <el-alert
        v-if="!trace.enabled"
        title="Agent Trace 未启用"
        description="服务端当前 TRACE_ENABLED=false，因此没有写入任何 Trace 记录；读取接口会返回空数据。开启后重新执行任务即可在此查看。"
        type="warning"
        :closable="false"
        show-icon
        class="mb-4"
      />

      <div class="summary-grid" data-testid="trace-summary">
        <div class="panel summary-card">
          <div class="summary-label">模型调用</div>
          <div class="summary-value">{{ trace.costs.calls }}</div>
          <div class="summary-hint">{{ trace.model_calls.length }} 条明细</div>
        </div>
        <div class="panel summary-card">
          <div class="summary-label">总 Token</div>
          <div class="summary-value">{{ formatTokens(trace.costs.total_tokens) }}</div>
          <div class="summary-hint">
            输入 {{ formatTokens(trace.costs.prompt_tokens) }} / 输出
            {{ formatTokens(trace.costs.completion_tokens) }}
          </div>
        </div>
        <div class="panel summary-card">
          <div class="summary-label">总成本</div>
          <div class="summary-value">{{ formatCost(trace.costs.cost_usd) }}</div>
          <div class="summary-hint">按模型单价估算</div>
        </div>
        <div class="panel summary-card">
          <div class="summary-label">工具调用</div>
          <div class="summary-value">{{ trace.tool_invocations.length }}</div>
          <div class="summary-hint">
            失败 {{ failedTools }} 次
          </div>
        </div>
        <div class="panel summary-card">
          <div class="summary-label">任务耗时</div>
          <div class="summary-value">{{ formatMs(totalMs) }}</div>
          <div class="summary-hint">{{ stageRows.length }} 个节点</div>
        </div>
      </div>

      <div class="panel mb-4">
        <div class="panel-head">
          节点瀑布
          <span class="head-meta">{{ trace.request_id }}</span>
        </div>
        <div v-if="stageRows.length" class="waterfall">
          <div v-for="row in stageRows" :key="row.id" class="wf-row">
            <div class="wf-label">
              <span class="wf-name">{{ row.label }}</span>
              <el-tag size="small" :type="row.status === 'error' ? 'danger' : 'success'">
                {{ row.status }}
              </el-tag>
            </div>
            <div class="wf-track">
              <div
                class="wf-bar"
                :class="row.status === 'error' ? 'is-error' : ''"
                :style="{ left: `${row.offsetPct}%`, width: `${row.widthPct}%` }"
              />
            </div>
            <div class="wf-ms">{{ formatMs(row.latencyMs) }}</div>
          </div>
        </div>
        <div v-else class="panel-empty">没有 stage 事件（Trace 可能未启用）</div>
      </div>

      <div class="trace-grid mb-4">
        <div class="panel">
          <div class="panel-head">模型调用</div>
          <el-table v-if="trace.model_calls.length" :data="trace.model_calls" size="small">
            <el-table-column prop="node" label="节点" width="150" show-overflow-tooltip>
              <template #default="{ row }">{{ row.node || '—' }}</template>
            </el-table-column>
            <el-table-column label="模型" min-width="150" show-overflow-tooltip>
              <template #default="{ row }">
                <div class="model-name">{{ row.model }}</div>
                <div class="model-provider">{{ row.provider }}</div>
              </template>
            </el-table-column>
            <el-table-column label="Token" width="110">
              <template #default="{ row }">{{ formatTokens(row.total_tokens) }}</template>
            </el-table-column>
            <el-table-column label="成本" width="110">
              <template #default="{ row }">{{ formatCost(row.cost_usd) }}</template>
            </el-table-column>
            <el-table-column label="延迟" width="100">
              <template #default="{ row }">{{ formatMs(row.latency_ms) }}</template>
            </el-table-column>
            <el-table-column label="标记" width="150">
              <template #default="{ row }">
                <el-tag v-if="row.estimated_tokens" size="small" type="info">估算 token</el-tag>
                <el-tag v-if="row.offline" size="small" type="warning" class="tag-gap">离线</el-tag>
                <el-tag v-if="row.fallback_from" size="small" type="warning" class="tag-gap">
                  fallback
                </el-tag>
              </template>
            </el-table-column>
          </el-table>
          <div v-else class="panel-empty">没有模型调用记录</div>
        </div>

        <div class="panel">
          <div class="panel-head">成本按模型</div>
          <el-table v-if="modelCosts.length" :data="modelCosts" size="small">
            <el-table-column prop="model" label="模型" min-width="130" show-overflow-tooltip />
            <el-table-column prop="calls" label="调用" width="80" />
            <el-table-column label="Token" width="110">
              <template #default="{ row }">{{ formatTokens(row.total_tokens) }}</template>
            </el-table-column>
            <el-table-column label="成本" width="120">
              <template #default="{ row }">{{ formatCost(row.cost_usd) }}</template>
            </el-table-column>
          </el-table>
          <div v-else class="panel-empty">没有成本数据</div>
        </div>
      </div>

      <div class="panel mb-4">
        <div class="panel-head">工具调用</div>
        <el-table v-if="trace.tool_invocations.length" :data="trace.tool_invocations" size="small">
          <el-table-column label="时间" width="180">
            <template #default="{ row }">{{ fmtTime(row.created_at) }}</template>
          </el-table-column>
          <el-table-column prop="tool" label="工具" min-width="150" show-overflow-tooltip />
          <el-table-column label="结果" width="90">
            <template #default="{ row }">
              <el-tag size="small" :type="row.ok ? 'success' : 'danger'">
                {{ row.ok ? 'ok' : 'fail' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="耗时" width="110">
            <template #default="{ row }">{{ formatMs(row.duration_ms) }}</template>
          </el-table-column>
          <el-table-column prop="error" label="错误" min-width="160" show-overflow-tooltip />
          <el-table-column prop="audit_id" label="审计 ID" width="150" show-overflow-tooltip />
        </el-table>
        <div v-else class="panel-empty">没有工具调用记录</div>
      </div>

      <div class="panel">
        <div class="panel-head">任务事件</div>
        <el-table v-if="trace.events.length" :data="trace.events" size="small">
          <el-table-column type="expand">
            <template #default="{ row }">
              <pre class="code-block">{{ pretty(row.data) }}</pre>
            </template>
          </el-table-column>
          <el-table-column label="时间" width="180">
            <template #default="{ row }">{{ fmtTime(row.created_at) }}</template>
          </el-table-column>
          <el-table-column label="类型" width="120">
            <template #default="{ row }">{{ eventLabel(row.type) }}</template>
          </el-table-column>
          <el-table-column prop="node" label="节点" width="170" show-overflow-tooltip>
            <template #default="{ row }">{{ row.node || '—' }}</template>
          </el-table-column>
          <el-table-column label="状态" width="110">
            <template #default="{ row }">
              <el-tag size="small" :type="statusTag(row.status)">{{ row.status || '—' }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="数据" min-width="220" show-overflow-tooltip>
            <template #default="{ row }">{{ summarize(row.data) }}</template>
          </el-table-column>
        </el-table>
        <div v-else class="panel-empty">没有任务事件</div>
      </div>
    </template>

    <template v-else-if="!loading">
      <div class="panel mb-4">
        <div class="panel-head">如何查看一次任务的 Trace</div>
        <div class="empty-guide">
          <div>
            在「AI 任务」完成一次执行后点击「查看 Trace」，或在右上角输入该次运行的
            <code>request_id</code>。Trace 关闭时这里会显示未启用提示。
          </div>
        </div>
      </div>

      <div class="panel">
        <div class="panel-head">
          最近模型调用
          <el-button size="small" text :loading="recentLoading" @click="loadRecent()">刷新</el-button>
        </div>
        <el-alert
          v-if="recentError"
          :title="`最近调用加载失败：${recentError}`"
          type="error"
          :closable="false"
          show-icon
          class="mb-3"
        />
        <div class="recent-summary">
          <span>调用 {{ recentCost?.calls ?? 0 }} 次</span>
          <span>Token {{ formatTokens(recentCost?.total_tokens) }}</span>
          <span>成本 {{ formatCost(recentCost?.cost_usd) }}</span>
        </div>
        <el-table v-if="recentCalls.length" :data="recentCalls" size="small">
          <el-table-column label="时间" width="180">
            <template #default="{ row }">{{ fmtTime(row.created_at) }}</template>
          </el-table-column>
          <el-table-column prop="node" label="节点" width="150" show-overflow-tooltip>
            <template #default="{ row }">{{ row.node || '—' }}</template>
          </el-table-column>
          <el-table-column prop="model" label="模型" min-width="140" show-overflow-tooltip />
          <el-table-column label="Token" width="100">
            <template #default="{ row }">{{ formatTokens(row.total_tokens) }}</template>
          </el-table-column>
          <el-table-column label="成本" width="110">
            <template #default="{ row }">{{ formatCost(row.cost_usd) }}</template>
          </el-table-column>
          <el-table-column label="操作" width="100">
            <template #default="{ row }">
              <el-button size="small" text type="primary" @click="openRequest(row.request_id)">
                查看
              </el-button>
            </template>
          </el-table-column>
        </el-table>
        <div v-else class="panel-empty">没有模型调用记录（Trace 可能未启用）</div>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { getCostSummary, getTaskTrace, listModelCalls } from '@/api/trace'
import type {
  TaskTrace,
  TraceCostSummary,
  TraceModelCall,
} from '@/types'
import {
  buildStageWaterfall,
  eventLabel,
  formatCost,
  formatMs,
  formatTokens,
  traceTotalMs,
} from '@/utils/trace'

const route = useRoute()
const router = useRouter()

const requestId = ref(queryString(route.query.request_id))
const loading = ref(false)
const error = ref('')
const trace = ref<TaskTrace | null>(null)

const recentLoading = ref(false)
const recentError = ref('')
const recentCalls = ref<TraceModelCall[]>([])
const recentCost = ref<TraceCostSummary | null>(null)

const stageRows = computed(() =>
  trace.value ? buildStageWaterfall(trace.value.events, totalMs.value) : [],
)
const totalMs = computed(() => (trace.value ? traceTotalMs(trace.value.events) : 0))
const failedTools = computed(
  () => trace.value?.tool_invocations.filter((tool) => !tool.ok).length ?? 0,
)
const modelCosts = computed(() => {
  const byModel = trace.value?.costs.by_model ?? {}
  return Object.entries(byModel).map(([model, value]) => ({
    model,
    calls: value.calls ?? 0,
    total_tokens: value.total_tokens ?? 0,
    cost_usd: value.cost_usd ?? 0,
  }))
})

function queryString(value: unknown): string {
  if (Array.isArray(value)) return String(value[0] ?? '')
  return value == null ? '' : String(value)
}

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

function summarize(data: Record<string, unknown> | undefined): string {
  if (!data || Object.keys(data).length === 0) return '—'
  return Object.entries(data)
    .map(([key, value]) => `${key}=${String(value)}`)
    .join(' · ')
}

function statusTag(status: string | null | undefined): 'success' | 'danger' | 'warning' | 'info' {
  if (!status) return 'info'
  if (status === 'error' || status === 'failed') return 'danger'
  if (status === 'running' || status === 'pending') return 'warning'
  if (status === 'ok' || status === 'completed' || status === 'finished') return 'success'
  return 'info'
}

async function load(force = false) {
  const id = requestId.value.trim()
  if (!id) {
    trace.value = null
    error.value = ''
    return
  }
  if (!force && trace.value?.request_id === id) return
  loading.value = true
  error.value = ''
  try {
    trace.value = await getTaskTrace(id)
    if (queryString(route.query.request_id) !== id) {
      await router.replace({ query: { ...route.query, request_id: id } })
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    loading.value = false
  }
}

async function loadRecent() {
  recentLoading.value = true
  recentError.value = ''
  try {
    const [calls, costs] = await Promise.all([
      listModelCalls({ limit: 20 }),
      getCostSummary({}),
    ])
    recentCalls.value = calls
    recentCost.value = costs
  } catch (err) {
    recentError.value = err instanceof Error ? err.message : String(err)
  } finally {
    recentLoading.value = false
  }
}

function openRequest(id: string) {
  if (!id) return
  requestId.value = id
  void load()
}

watch(
  () => route.query.request_id,
  (value) => {
    const next = queryString(value)
    if (!next || next === requestId.value) return
    requestId.value = next
    void load()
  },
)

onMounted(() => {
  if (requestId.value) {
    void load()
  } else {
    void loadRecent()
  }
})
</script>

<style scoped>
.mb-4 {
  margin-bottom: var(--eae-space-4);
}

.mb-3 {
  margin-bottom: var(--eae-space-3);
}

.request-input {
  width: 260px;
  margin-right: var(--eae-space-2);
}

.head-meta {
  margin-left: auto;
  color: var(--eae-text-muted);
  font-size: 12px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}

.summary-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: var(--eae-space-3);
  margin-bottom: var(--eae-space-4);
}

.summary-card {
  padding: var(--eae-space-3) var(--eae-space-4);
}

.summary-label {
  font-size: 12px;
  color: var(--eae-text-secondary);
}

.summary-value {
  font-size: 22px;
  font-weight: 600;
  color: var(--eae-text-primary);
  margin: var(--eae-space-1) 0;
}

.summary-hint {
  font-size: 11px;
  color: var(--eae-text-muted);
}

.waterfall {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.wf-row {
  display: grid;
  grid-template-columns: 220px 1fr 100px;
  align-items: center;
  gap: var(--eae-space-3);
}

.wf-label {
  display: flex;
  align-items: center;
  gap: var(--eae-space-2);
  min-width: 0;
}

.wf-name {
  font-size: 13px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.wf-track {
  position: relative;
  height: 16px;
  border-radius: var(--eae-radius-sm);
  background: var(--eae-surface-alt);
  border: 1px solid var(--eae-border);
  overflow: hidden;
}

.wf-bar {
  position: absolute;
  top: 0;
  bottom: 0;
  border-radius: 3px;
  background: var(--eae-primary);
  min-width: 2px;
}

.wf-bar.is-error {
  background: var(--eae-danger);
}

.wf-ms {
  text-align: right;
  font-size: 12px;
  color: var(--eae-text-secondary);
  font-variant-numeric: tabular-nums;
}

.trace-grid {
  display: grid;
  grid-template-columns: minmax(0, 2fr) minmax(0, 1fr);
  gap: var(--eae-space-3);
  align-items: start;
}

@media (max-width: 1199px) {
  .trace-grid {
    grid-template-columns: 1fr;
  }
}

.model-name {
  font-size: 13px;
}

.model-provider {
  font-size: 11px;
  color: var(--eae-text-muted);
}

.tag-gap {
  margin-left: var(--eae-space-1);
}

.code-block {
  background: var(--eae-surface-alt);
  border: 1px solid var(--eae-border);
  border-radius: var(--eae-radius-sm);
  padding: var(--eae-space-3);
  font-size: 12px;
  overflow-x: auto;
  white-space: pre;
}

.empty-guide {
  padding: var(--eae-space-2) 0;
  font-size: 13px;
  line-height: 1.7;
  color: var(--eae-text-secondary);
}

.empty-guide code {
  background: var(--eae-surface-alt);
  border: 1px solid var(--eae-border);
  border-radius: var(--eae-radius-sm);
  padding: 1px 4px;
  font-size: 12px;
}

.recent-summary {
  display: flex;
  gap: var(--eae-space-4);
  padding: var(--eae-space-2) 0 var(--eae-space-3);
  font-size: 12px;
  color: var(--eae-text-secondary);
}
</style>
